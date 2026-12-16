"""첨부 공고문(hwpx·hwp·PDF)에서 글자만 읽어낸다.

파일은 메모리에서만 다루고 디스크에 저장하거나 실행하지 않는다.
외부에서 온 파일이므로 크기를 제한하고, 깨졌거나 암호가 걸린 파일은 빈 글로 처리한다.
"""

from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib
from xml.etree import ElementTree

import olefile
from pypdf import PdfReader

MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_UNPACKED_BYTES = 30 * 1024 * 1024
MAX_PDF_PAGES = 15
TEXT_LIMIT = 20000

NOTICE_NAME = r"공고|공모|모집|안내|요강|계획|지침|개요"
FORM_NAME = r"신청서|서식|양식|서약|동의서|계획서|체크\s*리스트|포스터|리플릿|명단|증명|확인서|위임장|추천서|별지"


def pick_documents(files: list[dict], limit: int = 2) -> list[dict]:
    """신청서 양식은 빼고, 공고문으로 보이는 파일을 앞세워 고른다."""
    readable = [f for f in files if re.search(r"\.(hwpx|hwp|pdf)$", f["name"], re.IGNORECASE)]
    ranked = []
    for order, file in enumerate(readable):
        is_notice = bool(re.search(NOTICE_NAME, file["name"]))
        is_form = bool(re.search(FORM_NAME, file["name"]))
        if is_form and not re.search(r"공고문|모집\s*공고|모집\s*요강", file["name"]):
            continue
        ranked.append((not is_notice, order, file))
    picked, seen = [], set()
    for _, _, file in sorted(ranked, key=lambda row: row[:2]):
        stem = re.sub(r"\.\w+$", "", file["name"])  # 같은 문서를 hwpx와 PDF로 함께 올린 경우 하나만
        if stem not in seen:
            seen.add(stem)
            picked.append(file)
    return picked[:limit]


def read_text(data: bytes) -> str:
    """확장자가 틀린 경우가 있어 파일 앞부분의 표식으로 형식을 판별한다."""
    try:
        if data.startswith(b"PK"):
            text = _read_hwpx(data)
        elif data.startswith(b"\xd0\xcf\x11\xe0"):
            text = _read_hwp(data)
        elif data.lstrip()[:4] == b"%PDF":
            text = _read_pdf(data)
        else:
            return ""
    except Exception:  # 손상된 파일은 형식별로 온갖 예외를 낸다. 첨부 하나 때문에 수집을 멈추지 않는다.
        return ""
    lines = (re.sub(r"[ \t\xa0　]+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)[:TEXT_LIMIT]


# --------------------------------------------------------------------------- hwpx (ZIP + XML)

def _read_hwpx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        sections = [info for info in archive.infolist() if re.fullmatch(r"Contents/section\d+\.xml", info.filename)]
        if sum(info.file_size for info in sections) > MAX_UNPACKED_BYTES:
            return ""
        sections.sort(key=lambda info: int(re.search(r"\d+", info.filename)[0]))
        return "\n".join(_hwpx_block(ElementTree.fromstring(archive.read(info))) for info in sections)


def _tag(node) -> str:
    return node.tag.rsplit("}", 1)[-1]


def _hwpx_block(node) -> str:
    """문단은 한 줄로, 표는 행마다 한 줄로 만든다."""
    name = _tag(node)
    if name == "t":
        return "".join(node.itertext())
    if name == "lineBreak":
        return "\n"
    if name == "tab":
        return " "
    if name == "tbl":
        rows = []
        for row in (child for child in node if _tag(child) == "tr"):
            cells = [_hwpx_block(cell).strip() for cell in row if _tag(cell) == "tc"]
            rows.append(" ".join(cell for cell in cells if cell))
        return "\n" + "\n".join(rows) + "\n"
    text = "".join(_hwpx_block(child) for child in node)
    return text + "\n" if name == "p" else text


# --------------------------------------------------------------------------- hwp 5.x (OLE)

HWP_PARA_TEXT = 67
SINGLE_CONTROLS = {0, 10, 13, *range(24, 32)}  # 한 글자 크기의 제어 문자. 나머지 제어 문자는 8글자를 차지한다.


def _read_hwp(data: bytes) -> str:
    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        if not ole.exists("FileHeader"):
            return ""
        flags = struct.unpack_from("<I", ole.openstream("FileHeader").read(), 36)[0]
        if flags & 0b110:  # 암호 문서, 배포용 문서는 본문이 암호화되어 있다
            return ""
        names = [entry for entry in ole.listdir() if entry[0] == "BodyText"]
        names.sort(key=lambda entry: int(re.search(r"\d+", entry[1])[0]))
        parts = []
        for entry in names:
            body = ole.openstream(entry).read()
            if flags & 1:
                body = zlib.decompressobj(-15).decompress(body, MAX_UNPACKED_BYTES)
            parts.append(_hwp_section(body))
        return "\n".join(parts)


def _hwp_section(body: bytes) -> str:
    lines, position = [], 0
    while position + 4 <= len(body):
        header = struct.unpack_from("<I", body, position)[0]
        position += 4
        size = header >> 20
        if size == 0xFFF:
            size = struct.unpack_from("<I", body, position)[0]
            position += 4
        if header & 0x3FF == HWP_PARA_TEXT:
            lines.append(_hwp_paragraph(body[position:position + size]))
        position += size
    return "\n".join(lines)


def _hwp_paragraph(raw: bytes) -> str:
    codes = struct.unpack(f"<{len(raw) // 2}H", raw[:len(raw) // 2 * 2])
    units, index = [], 0
    while index < len(codes):
        code = codes[index]
        if code >= 32:
            units.append(code)
        elif code in (9, 10, 30, 31):
            units.append(10 if code == 10 else 32)
        index += 1 if code >= 32 or code in SINGLE_CONTROLS else 8
    return struct.pack(f"<{len(units)}H", *units).decode("utf-16-le", "ignore")


# --------------------------------------------------------------------------- PDF

def _read_pdf(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        return ""
    return "\n".join((page.extract_text() or "") for page in reader.pages[:MAX_PDF_PAGES])
