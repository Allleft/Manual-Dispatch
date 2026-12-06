"""Read the main text story of a Word 97–2003 binary document (MS-DOC)."""

from io import BytesIO
from struct import Struct, error as StructError


OLE_SIGNATURE = bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")
MAX_WORD_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARACTERS = 250_000
MAX_TEXT_PIECES = 16_384
_U16 = Struct("<H")
_U32 = Struct("<I")
_SPAN = Struct("<II")


def extract_legacy_word_text(payload):
    if not payload.startswith(OLE_SIGNATURE) or len(payload) > MAX_WORD_BYTES:
        raise ValueError("Invalid legacy Word DOC signature or size")
    try:
        import olefile
    except ImportError as error:
        raise ValueError("Legacy Word DOC support requires olefile from requirements.txt") from error

    try:
        with olefile.OleFileIO(BytesIO(payload), raise_defects=olefile.DEFECT_INCORRECT) as document:
            main = _read_stream(document, "WordDocument", len(payload))
            ident, version = _U16.unpack_from(main, 0)[0], _U16.unpack_from(main, 2)[0]
            if ident != 0xA5EC or version not in (0x00C1, 0x00D9, 0x0101, 0x010C, 0x0112):
                raise ValueError("Expected a Word 97–2003 DOC document")
            flags = _U16.unpack_from(main, 10)[0]
            if flags & 0x8100:
                raise ValueError("Encrypted or password-protected Word DOC files are unsupported")
            table = _read_stream(document, "1Table" if flags & 0x0200 else "0Table", len(payload))
            text = _read_main_story(main, table)
    except (OSError, StructError, IndexError, OverflowError) as error:
        raise ValueError("Unable to read legacy Word DOC text") from error

    # Paragraph, manual line break and table cell marks delimit docket fields.
    # The inline-object marker has no text (for example, a barcode image).
    result = text.translate(str.maketrans({"\r": "\n", "\v": "\n", "\x07": "\n", "\x01": ""})).strip()
    if not result:
        raise ValueError("Legacy Word DOC did not contain extractable body text")
    return result


def _read_stream(document, name, max_size):
    if not document.exists(name) or not 0 < document.get_size(name) <= max_size:
        raise ValueError(f"Missing or invalid Word DOC {name} stream")
    with document.openstream(name) as stream:
        return stream.read(max_size + 1)


def _read_main_story(main, table):
    # FIB sections follow variable-length word and long arrays. ccpText is
    # FibRgLw97[3] and fcClx/lcbClx is pair 33 in FibRgFcLcb97.
    lw = 34 + 2 * _U16.unpack_from(main, 32)[0]
    long_count = _U16.unpack_from(main, lw)[0]
    pairs = lw + 2 + 4 * long_count
    if long_count < 4 or _U16.unpack_from(main, pairs)[0] <= 33:
        raise ValueError("Incomplete Word DOC file information block")
    characters = _U32.unpack_from(main, lw + 2 + 12)[0]
    offset, length = _SPAN.unpack_from(main, pairs + 2 + 33 * 8)
    if not 0 < characters <= MAX_TEXT_CHARACTERS or not 0 < length <= len(table) - offset:
        raise ValueError("Invalid or oversized Word DOC text span")

    # Clx contains optional property records followed by one text piece table.
    clx = table[offset:offset + length]
    cursor = 0
    while cursor < length and clx[cursor] == 1:
        cursor += 3 + _U16.unpack_from(clx, cursor + 1)[0]
    if cursor >= length or clx[cursor] != 2:
        raise ValueError("Invalid Word DOC piece table")
    size = _U32.unpack_from(clx, cursor + 1)[0]
    pieces = clx[cursor + 5:]
    count, remainder = divmod(size - 4, 12)
    if len(pieces) != size or remainder or not 0 < count <= MAX_TEXT_PIECES:
        raise ValueError("Invalid or oversized Word DOC piece table")

    positions = [value for (value,) in _U32.iter_unpack(pieces[:4 * (count + 1)])]
    if positions[0] != 0 or positions[-1] < characters or any(a >= b for a, b in zip(positions, positions[1:])):
        raise ValueError("Invalid Word DOC character positions")
    result = []
    for index, start in enumerate(positions[:-1]):
        if start >= characters:
            break
        width = min(positions[index + 1], characters) - start
        location = _U32.unpack_from(pieces, 4 * (count + 1) + 8 * index + 2)[0]
        if location & 0x80000000:
            raise ValueError("Invalid Word DOC text offset")
        compressed = location & 0x40000000
        offset = (location & 0x3FFFFFFF) // 2 if compressed else location
        end = offset + width * (1 if compressed else 2)
        if end > len(main):
            raise ValueError("Word DOC text extends outside the document stream")
        encoding = "cp1252" if compressed else "utf-16-le"
        result.append(main[offset:end].decode(encoding, errors="replace"))
    return "".join(result)
