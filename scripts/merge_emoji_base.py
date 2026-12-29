import copy
import os
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import ttProgram
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
from fontTools.ttLib.tables._g_l_y_f import Glyph, GlyphCoordinates

BASE_FONT = "iOS Bold Font TANN.ttf"
EMOJI_FONT = "fonts/emoji.ttf"
OUT_FONT = "build/iOS_Bold_Emoji264_merged.ttf"


def scale_glyph(orig_glyph, base_glyf, scale, name_map):
    orig_glyph.expand(base_glyf)
    g = copy.deepcopy(orig_glyph)

    if g.numberOfContours > 0 and getattr(g, "coordinates", None):
        g.coordinates = GlyphCoordinates(
            [(round(x * scale), round(y * scale)) for x, y in g.coordinates]
        )
        g.program = ttProgram.Program()
        g.program.fromBytecode(b"")
    elif g.isComposite():
        for comp in g.components:
            comp.glyphName = name_map.get(comp.glyphName, ".notdef")
            if comp.flags & 0x0002:  # ARGS_ARE_XY_VALUES
                comp.x = round(comp.x * scale)
                comp.y = round(comp.y * scale)
                if not (-128 <= comp.x <= 127 and -128 <= comp.y <= 127):
                    comp.flags |= 0x0001  # ARG_1_AND_2_ARE_WORDS
            comp.flags &= ~0x0100  # clear WE_HAVE_INSTRUCTIONS
        g.program = ttProgram.Program()
        g.program.fromBytecode(b"")

    return g


def main():
    os.makedirs("build", exist_ok=True)

    emoji = TTFont(EMOJI_FONT)
    base = TTFont(BASE_FONT)

    orig_cbdt_bytes = len(emoji.getTableData("CBDT")) if "CBDT" in emoji else 0
    orig_cblc_bytes = len(emoji.getTableData("CBLC")) if "CBLC" in emoji else 0

    emoji_upm = emoji["head"].unitsPerEm
    base_upm = base["head"].unitsPerEm
    scale = emoji_upm / base_upm

    print(f"Emoji UPM: {emoji_upm}, Base UPM: {base_upm}, Scale: {scale:.4f}")
    print("Emoji tables before:", sorted(emoji.keys()))
    print("Base tables before:", sorted(base.keys()))
    print(f"Original CBDT: {orig_cbdt_bytes:,} bytes | CBLC: {orig_cblc_bytes:,} bytes")

    if "glyf" not in base or "loca" not in base:
        raise RuntimeError("Font base tidak memiliki tabel glyf/loca (bukan TrueType).")
    if "CBDT" not in emoji or "CBLC" not in emoji:
        raise RuntimeError("Font emoji tidak memiliki tabel CBDT/CBLC.")

    orig_order = list(emoji.getGlyphOrder())
    base_order = list(base.getGlyphOrder())
    existing = set(orig_order)

    # WAJIB: decompile tabel yg bergantung pada numGlyphs/glyphOrder SEBELUM diubah
    emoji_hmtx = emoji["hmtx"].metrics
    emoji_vmtx = emoji["vmtx"].metrics if "vmtx" in emoji else None
    emoji_cmap = dict(emoji.getBestCmap() or {})
    base_cmap = dict(base.getBestCmap() or {})
    if "post" in emoji:
        _ = emoji["post"].formatType

    print(
        f"Original emoji glyphs: {len(orig_order)} | "
        f"hhea.numberOfHMetrics: {emoji['hhea'].numberOfHMetrics}"
    )

    # Beri prefix pada glyph teks agar tidak bentrok dengan nama glyph emoji
    name_map = {".notdef": ".notdef"}
    added_pairs = []
    for gname in base_order:
        if gname == ".notdef":
            continue
        candidate = f"txt_{gname}"
        while candidate in existing:
            candidate += "_"
        existing.add(candidate)
        name_map[gname] = candidate
        added_pairs.append((gname, candidate))

    new_order = orig_order + [new_name for _, new_name in added_pairs]

    # Buat tabel glyf & loca baru: slot emoji dibiarkan kosong, huruf masuk di belakang
    glyf = newTable("glyf")
    glyf.glyphs = {}
    for gname in orig_order:
        empty = Glyph()
        empty.numberOfContours = 0
        glyf.glyphs[gname] = empty

    base_glyf = base["glyf"]
    for orig_gname, new_gname in added_pairs:
        glyf.glyphs[new_gname] = scale_glyph(base_glyf[orig_gname], base_glyf, scale, name_map)

    emoji.sfntVersion = "\x00\x01\x00\x00"
    emoji.setGlyphOrder(new_order)
    glyf.glyphOrder = list(new_order)
    emoji["glyf"] = glyf
    emoji["loca"] = newTable("loca")
    emoji["head"].indexToLocFormat = 1
    emoji["head"].macStyle = base["head"].macStyle

    # Upgrade maxp ke TrueType v1.0 agar tabel glyf/loca valid
    maxp = newTable("maxp")
    maxp.tableVersion = 0x00010000
    maxp.numGlyphs = len(new_order)
    maxp.maxPoints = 0
    maxp.maxContours = 0
    maxp.maxCompositePoints = 0
    maxp.maxCompositeContours = 0
    maxp.maxZones = 1
    maxp.maxTwilightPoints = 0
    maxp.maxStorage = 0
    maxp.maxFunctionDefs = 0
    maxp.maxInstructionDefs = 0
    maxp.maxStackElements = 0
    maxp.maxSizeOfInstructions = 0
    maxp.maxComponentElements = 0
    maxp.maxComponentDepth = 0
    emoji["maxp"] = maxp

    # Tambahkan metrik horizontal (hmtx) & vertikal (vmtx) untuk glyph teks
    base_hmtx = base["hmtx"].metrics
    for orig_gname, new_gname in added_pairs:
        aw, lsb = base_hmtx[orig_gname]
        emoji_hmtx[new_gname] = (max(0, round(aw * scale)), round(lsb * scale))

    if emoji_vmtx is not None:
        default_vm = emoji_vmtx.get(".notdef", (emoji_upm, 0))
        for _, new_gname in added_pairs:
            emoji_vmtx[new_gname] = default_vm

    # Gabungkan cmap: ASCII dasar & nbspace diprioritaskan ke font teks
    overlaps = sorted(set(emoji_cmap.keys()) & set(base_cmap.keys()))
    print(f"Overlapping codepoints ({len(overlaps)}):", [hex(c) for c in overlaps[:40]])

    base_priority = set(range(0x0020, 0x007F)) | {0x00A0}
    additions = {}
    for cp, gname in base_cmap.items():
        if gname == ".notdef" or gname not in name_map:
            continue
        if cp not in emoji_cmap or cp in base_priority:
            additions[cp] = name_map[gname]

    has_win_bmp = False
    for st in emoji["cmap"].tables:
        if not st.isUnicode() or st.format == 14:
            continue
        if st.format == 4:
            if st.platformID == 3 and st.platEncID == 1:
                has_win_bmp = True
            for cp, new_gname in additions.items():
                if cp < 0xFFFF:
                    st.cmap[cp] = new_gname
        elif st.format == 12:
            for cp, new_gname in additions.items():
                st.cmap[cp] = new_gname
        elif st.format in (0, 6):
            for cp, new_gname in additions.items():
                if cp < 0xFFFF:
                    st.cmap[cp] = new_gname

    if not has_win_bmp:
        st4 = CmapSubtable.newSubtable(4)
        st4.platformID = 3
        st4.platEncID = 1
        st4.language = 0
        merged_bmp = {cp: gn for cp, gn in emoji_cmap.items() if cp < 0xFFFF}
        for cp, gn in additions.items():
            if cp < 0xFFFF:
                merged_bmp[cp] = gn
        st4.cmap = merged_bmp
        emoji["cmap"].tables.append(st4)

    # Gunakan post format 3.0 agar ringkas & aman di Android
    if "post" in emoji:
        post = emoji["post"]
        post.formatType = 3.0
        post.extraNames = []
        post.mapping = {}
        if "post" in base:
            post.underlinePosition = round(base["post"].underlinePosition * scale)
            post.underlineThickness = max(1, round(base["post"].underlineThickness * scale))

    # Gabungkan metrik vertikal & bit Unicode OS/2
    e_hhea = emoji["hhea"]
    b_hhea = base["hhea"]
    e_hhea.ascent = max(e_hhea.ascent, round(b_hhea.ascent * scale))
    e_hhea.descent = min(e_hhea.descent, round(b_hhea.descent * scale))
    e_hhea.lineGap = max(e_hhea.lineGap, round(b_hhea.lineGap * scale))

    e_os2 = emoji["OS/2"]
    b_os2 = base["OS/2"]
    e_os2.sTypoAscender = max(e_os2.sTypoAscender, round(b_os2.sTypoAscender * scale))
    e_os2.sTypoDescender = min(e_os2.sTypoDescender, round(b_os2.sTypoDescender * scale))
    e_os2.usWinAscent = max(e_os2.usWinAscent, round(b_os2.usWinAscent * scale))
    e_os2.usWinDescent = max(e_os2.usWinDescent, round(b_os2.usWinDescent * scale))
    e_os2.usWeightClass = b_os2.usWeightClass
    e_os2.usWidthClass = b_os2.usWidthClass
    e_os2.fsSelection = b_os2.fsSelection
    e_os2.fsType = 0

    if e_os2.version >= 2 and b_os2.version >= 2:
        e_os2.sxHeight = round(b_os2.sxHeight * scale)
        e_os2.sCapHeight = round(b_os2.sCapHeight * scale)

    for attr in ("ulUnicodeRange1", "ulUnicodeRange2", "ulUnicodeRange3", "ulUnicodeRange4"):
        setattr(e_os2, attr, getattr(e_os2, attr) | getattr(b_os2, attr))
    if e_os2.version >= 1 and b_os2.version >= 1:
        for attr in ("ulCodePageRange1", "ulCodePageRange2"):
            setattr(e_os2, attr, getattr(e_os2, attr) | getattr(b_os2, attr))

    # Beri nama unik agar tidak bentrok cache font di zFont 3 / XOS
    family = "iOS Bold Emoji 264"
    subfamily = "Bold" if b_os2.usWeightClass >= 600 else "Regular"
    full_name = f"{family} {subfamily}" if subfamily != "Regular" else family
    ps_name = "iOSBoldEmoji264-Bold" if subfamily == "Bold" else "iOSBoldEmoji264"

    name_table = emoji["name"]
    name_table.removeNames(platformID=1)
    for name_id, val in {
        1: family,
        2: subfamily,
        3: f"1.000;{ps_name}",
        4: full_name,
        5: "Version 1.000",
        6: ps_name,
        16: family,
        17: subfamily,
    }.items():
        name_table.setName(val, name_id, 3, 1, 0x0409)

    print(f"Total glyphs: {len(orig_order)} emoji + {len(added_pairs)} text = {len(new_order)}")
    print(f"Saving merged font to {OUT_FONT}...")
    emoji.save(OUT_FONT)

    # Verifikasi ulang file hasil merge
    size_mb = os.path.getsize(OUT_FONT) / (1024 * 1024)
    verify = TTFont(OUT_FONT)
    new_cbdt_bytes = len(verify.getTableData("CBDT"))
    new_cblc_bytes = len(verify.getTableData("CBLC"))
    v_cmap = verify.getBestCmap() or {}

    print(f"Output size: {size_mb:.2f} MB")
    print("Output tables:", sorted(verify.keys()))
    print(f"Output maxp: v{verify['maxp'].tableVersion:#x}, numGlyphs={verify['maxp'].numGlyphs}")
    print(f"Verified CBDT: {new_cbdt_bytes:,} bytes (match={new_cbdt_bytes == orig_cbdt_bytes})")
    print(f"Verified CBLC: {new_cblc_bytes:,} bytes (match={new_cblc_bytes == orig_cblc_bytes})")
    print(f"Merged cmap count: {len(v_cmap)}")

    for ch in ("A", "a", "0", " ", "!", "😀", "❤", "🔥"):
        print(f"  U+{ord(ch):04X} ({ch}): {v_cmap.get(ord(ch))}")


if __name__ == "__main__":
    main()
