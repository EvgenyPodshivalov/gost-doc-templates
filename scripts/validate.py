#!/usr/bin/env python3
"""Автоматическая проверка инвариантов репозитория gost-doc-templates."""

import collections
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# Существительное «данные» допустимо; отфильтровываем указательное местоимение «данный», канцелярит и слова-отмычки.
STRICT_STOPWORDS = [
    "является", "являются", "представляет собой", "представляют собой",
    "в рамках", "в целях", "данный", "данная", "данное",
    "данного", "данной", "данном", "указанный", "указанная", "указанное",
    "указанных", "указанного", "указанной",
    "таким образом", "кроме того", "в свою очередь",
]
STOP_RE = re.compile(r"\b(" + "|".join(STRICT_STOPWORDS) + r")\b", re.IGNORECASE)
CRUTCH_RE = re.compile(r"\b([а-яё]*контур[а-яё]*|артефакт[а-яё]*)\b", re.IGNORECASE)
DOUBLE_DOT_CODE_RE = re.compile(r"`[^`\n]+\.[*_]*`\.")
LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
PLACEHOLDER_RE = re.compile(r"\{\{[А-ЯЁA-Z0-9_]+\}\}")
GOST_REF_RE = re.compile(r"\b(?:ГОСТ|п\.\s*\d)")
# Служебные русские основы, которые не считаются локальным эхом
STEM_SKIP = {
    "котор", "такой", "такая", "такое", "такие", "таких", "таким", "такого",
    "этот", "этого", "этому", "этом", "этой", "этих", "этим", "этими",
    "чтобы", "потом", "потому", "когда", "после", "перед", "между", "через",
    "внутри", "только", "также", "очень", "более", "менее", "сразу", "часто",
    "нужно", "можно", "нельзя", "должн", "может", "могут", "будет", "будут",
    "если", "либо", "даже", "всего", "своей", "своих", "своим", "один",
    "одной", "одном", "други", "друго", "здесь", "кажд", "пока", "почти",
    "выше", "ниже", "вмест", "кроме", "однак", "поэто", "тогда", "тепер",
    "любой", "любые", "любых", "любым", "новую", "новых", "новый", "часть",
    "данны", "данн", "разд", "пункт", "табли", "строк", "работ", "делат",
    "пишут", "берут", "стоит", "прове", "докум", "систе", "прогр", "испыт",
    "требо", "станд", "заказ", "шабло", "разде", "компл", "руков", "экспл",
    "сцена", "прото", "коман", "разра", "поста", "стенд", "режим", "функц",
    "опера", "польз", "проце", "трасс", "верси", "номер", "файл", "заглу",
    "сборк", "правк", "описа", "прави", "приём", "подго", "обесп", "выпол",
    "поряд", "услов", "соотв", "крите", "запол", "проду", "основ", "значе",
    "входя", "выход", "резул", "списо", "приме", "обяза", "включ", "средс",
    "инфор", "запис", "измен", "лист", "объём", "задан", "конфи", "архив",
    "прило", "форм", "облад", "наиме", "обозн", "оформ", "указы", "читат",
    "источ", "контр", "дейст", "админ", "секре", "парол", "ролев", "досту",
    "учётн", "средн", "техни", "автом", "подси", "взаим", "переч", "сведе",
    "замеч", "запрос", "ошибк", "сообщ", "этапа", "сроки", "органи", "ответ",
    "реали", "наст", "прош", "данн", "также", "будет", "нужно", "даже",
}
TOC_EXPECTED_TEMPLATES = {
    "templates/pmi/pmi-gost-r-59795.md",
    "templates/design/explanatory-note-gost-r-59795.md",
    "templates/design/automated-functions-gost-r-59795.md",
    "templates/design/task-statement-gost-r-59795.md",
    "templates/design/system-description-gost-r-59795.md",
    "templates/guides/user-guide-gost-r-59795.md",
    "templates/guides/admin-guide-gost-19.503.md",
    "templates/guides/programmer-guide-gost-19.504.md",
    "templates/guides/user-guide-gost-19.505.md",
}


def _check_prose_block(rel: pathlib.Path, lineno: int, label: str, text: str, errors: list[str]) -> None:
    vis = re.sub(r"!?\[([^\]]*)\]\([^)]+\)", r"\1", text).strip()
    if len(vis) > 1050:
        errors.append(f"{rel}:{lineno}: {label} превышает 1050 симв. ({len(vis)})")
    semicolons = vis.count(";")
    gost_refs = len(GOST_REF_RE.findall(vis))
    if semicolons >= 5 or (len(vis) > 550 and gost_refs >= 7):
        errors.append(f"{rel}:{lineno}: {label} — справочный каталог ГОСТ в одном абзаце ({len(vis)} симв., ГОСТ/п.={gost_refs})")
    no_code = re.sub(r"`[^`]+`", " ", vis)
    counts: collections.Counter[str] = collections.Counter()
    samples: dict[str, str] = {}
    for w in re.findall(r"[а-яё]{5,}", no_code.lower()):
        st = w[:5]
        if st in STEM_SKIP or w[:6] in STEM_SKIP or w in STEM_SKIP:
            continue
        counts[st] += 1
        samples.setdefault(st, w)
    for st, cnt in counts.items():
        if cnt >= 4:
            errors.append(f"{rel}:{lineno}: {label} — локальный повтор основы «{samples[st]}» ({cnt} раз)")


def _check_reference_styles(ref_doc: pathlib.Path, errors: list[str]) -> None:
    with zipfile.ZipFile(ref_doc) as zf:
        doc_root = ET.fromstring(zf.read("word/document.xml"))
        styles_root = ET.fromstring(zf.read("word/styles.xml"))
        settings_xml = zf.read("word/settings.xml").decode("utf-8")
        font_table_xml = zf.read("word/fontTable.xml").decode("utf-8")
    sect = doc_root.find(f".//{W_NS}sectPr")
    if sect is None:
        errors.append("В templates/gost-reference.docx отсутствует sectPr")
        return
    pgsz = sect.find(f"{W_NS}pgSz")
    pgmar = sect.find(f"{W_NS}pgMar")
    if pgsz is None or pgsz.attrib.get(f"{W_NS}w") != "11906" or pgsz.attrib.get(f"{W_NS}h") != "16838":
        errors.append("В templates/gost-reference.docx неверный формат листа A4 (ожидалось 11906×16838 dxa)")
    expected_mar = {"left": "1701", "right": "850", "top": "1134", "bottom": "1134"}
    if pgmar is None or any(pgmar.attrib.get(f"{W_NS}{k}") != v for k, v in expected_mar.items()):
        errors.append("В templates/gost-reference.docx неверные поля (ожидалось 30/15/20/20 мм)")

    if 'updateFields' not in settings_xml or 'val="true"' not in settings_xml:
        errors.append("gost-reference.docx: в word/settings.xml отсутствует updateFields=true для автообновления TOC")
    if 'ru-RU' not in settings_xml:
        errors.append("gost-reference.docx: в word/settings.xml не задана локаль ru-RU")
    styles_raw = ET.tostring(styles_root, encoding="unicode")
    for bad_lang in ("zh-CN", "ar-SA"):
        if bad_lang in styles_raw:
            errors.append(f"gost-reference.docx: в word/styles.xml остался язык {bad_lang}")

    styles = {s.attrib.get(f"{W_NS}styleId"): s for s in styles_root.findall(f"{W_NS}style")}
    for sid in ("BodyText", "FirstParagraph"):
        st = styles.get(sid)
        ind = st.find(f".//{W_NS}ind") if st is not None else None
        if ind is None or ind.attrib.get(f"{W_NS}firstLine") != "709":
            errors.append(f"gost-reference.docx: в стиле {sid} отсутствует абзацный отступ 1,25 см (firstLine=709, п. 5.1.4)")
        if st is not None:
            sp = st.find(f".//{W_NS}spacing")
            jc = st.find(f".//{W_NS}jc")
            sz = st.find(f".//{W_NS}sz")
            if sp is None or sp.attrib.get(f"{W_NS}line") != "360":
                errors.append(f"gost-reference.docx: в стиле {sid} отсутствует полуторный интервал (line=360)")
            if jc is None or jc.attrib.get(f"{W_NS}val") != "both":
                errors.append(f"gost-reference.docx: в стиле {sid} нет выравнивания по ширине (jc=both)")
            if sz is None or sz.attrib.get(f"{W_NS}val") != "28":
                errors.append(f"gost-reference.docx: в стиле {sid} не задан кегль 14 пт (sz=28)")
    c_ind = styles["Compact"].find(f".//{W_NS}ind") if "Compact" in styles else None
    if c_ind is None or c_ind.attrib.get(f"{W_NS}firstLine") != "0":
        errors.append("gost-reference.docx: в стиле Compact должен быть явный сброс firstLine=0")
    tbl = styles.get("Table")
    tbl_borders = tbl.find(f".//{W_NS}tblBorders") if tbl is not None else None
    if tbl_borders is None:
        errors.append("gost-reference.docx: в стиле Table отсутствует сетка tblBorders (п. 6.8.5 ГОСТ Р 2.105-2019)")
    else:
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = tbl_borders.find(f"{W_NS}{side}")
            if el is None or el.attrib.get(f"{W_NS}val") != "single":
                errors.append(f"gost-reference.docx: в стиле Table отсутствует граница {side}=single")
        fr_bottom = tbl.find(f".//{W_NS}tblStylePr[@{W_NS}type='firstRow']//{W_NS}bottom")
        if fr_bottom is None or fr_bottom.attrib.get(f"{W_NS}val") != "double":
            errors.append("gost-reference.docx: в стиле Table отсутствует двойная линия под головкой (п. 6.8.5)")
    for hsid, st in styles.items():
        if (
            hsid.startswith("Heading")
            or hsid in ("Title", "TitleChar", "Subtitle", "SubtitleChar", "TOCHeading", "Hyperlink")
        ):
            raw_st = ET.tostring(st, encoding="unicode")
            for bad_theme in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme", "themeColor", "themeShade"):
                if bad_theme in raw_st:
                    errors.append(f"gost-reference.docx: в стиле {hsid} осталась тема {bad_theme}")
            rf = st.find(f".//{W_NS}rFonts")
            if rf is None or rf.attrib.get(f"{W_NS}ascii") != "Times New Roman":
                errors.append(f"gost-reference.docx: в стиле {hsid} не задан явный шрифт Times New Roman")
            col = st.find(f".//{W_NS}color")
            if col is None or col.attrib.get(f"{W_NS}val") != "000000":
                errors.append(f"gost-reference.docx: в стиле {hsid} цвет не 000000")
    for msid in ("SourceCode", "VerbatimChar"):
        st = styles.get(msid)
        if st is None:
            errors.append(f"gost-reference.docx: отсутствует стиль {msid}")
            continue
        rf = st.find(f".//{W_NS}rFonts")
        mono_font = rf.attrib.get(f"{W_NS}ascii") if rf is not None else None
        if not mono_font or mono_font not in font_table_xml:
            errors.append(f"gost-reference.docx: шрифт '{mono_font}' из стиля {msid} отсутствует в word/fontTable.xml")


def fail(errors: list[str]) -> int:
    for err in errors:
        print(f"[FAIL] {err}", file=sys.stderr)
    print(f"\nНайдено ошибок: {len(errors)}", file=sys.stderr)
    return 1


def main() -> int:
    errors: list[str] = []
    md_files = sorted(ROOT.rglob("*.md"))

    # 1. Лимит длины skill/SKILL.md (<= 8000 символов без YAML-фронтматтера)
    skill_path = ROOT / "skill/SKILL.md"
    skill_txt = skill_path.read_text(encoding="utf-8")
    body_txt = re.sub(r"^---\n.*?\n---\n+", "", skill_txt, flags=re.DOTALL)
    if len(body_txt) > 8000:
        errors.append(f"skill/SKILL.md без YAML = {len(body_txt)} символов (лимит 8000)")

    # 2. Внутренние относительные ссылки во всех .md
    for f in md_files:
        txt = f.read_text(encoding="utf-8")
        for m in LINK_RE.finditer(txt):
            target = m.group(2).strip()
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel_part = target.split("#")[0]
            if not rel_part:
                continue
            if not (f.parent / rel_part).resolve().exists():
                errors.append(f"{f.relative_to(ROOT)}: битая ссылка '{target}'")

    # 3. Шаблоны: парность {{...}}, отсутствие {{...}} в <!-- --> и строках >,
    #    префикс > **Как заполнять.**, отсутствие дублей одной заглушки в разных графах строки таблицы
    tmpl_files = sorted((ROOT / "templates").rglob("*.md"))
    for f in tmpl_files:
        rel = f.relative_to(ROOT)
        txt = f.read_text(encoding="utf-8")
        for comment in re.findall(r"<!--.*?-->", txt, flags=re.DOTALL):
            if "{{" in comment or "}}" in comment:
                errors.append(f"{rel}: двойные фигурные скобки внутри HTML-комментария ломают grep")

        prev_gt = False
        in_code = False
        hint_buf: list[str] = []
        hint_start = 0

        def _flush_hint() -> None:
            nonlocal hint_start
            if hint_buf:
                _check_prose_block(rel, hint_start, "подсказка '>'", " ".join(hint_buf), errors)
                hint_buf.clear()
                hint_start = 0

        for lineno, line in enumerate(txt.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```"):
                _flush_hint()
                in_code = not in_code
            if not in_code and line.startswith(">"):
                if not prev_gt and "**Как заполнять.**" not in line:
                    errors.append(f"{rel}:{lineno}: блок '>' не начинается с '> **Как заполнять.**'")
                if re.search(r"\{\{[^{}]+\}\}", line):
                    errors.append(f"{rel}:{lineno}: заглушка {{{{...}}}} внутри строки пояснения '>'")
                sm = STOP_RE.findall(line)
                if sm:
                    errors.append(f"{rel}:{lineno}: стоп-слово в пояснении ({', '.join(sm)})")
                inner = line[1:].lstrip()
                if not inner or inner.startswith(("-", "* ")):
                    _flush_hint()
                    if inner:
                        _check_prose_block(rel, lineno, "пункт подсказки '>'", inner, errors)
                else:
                    if not hint_buf:
                        hint_start = lineno
                    hint_buf.append(inner)
                prev_gt = True
            else:
                _flush_hint()
                prev_gt = False
                if (
                    not in_code
                    and stripped
                    and not stripped.startswith(("#", "|", "<!--", "-->", "-", "* "))
                ):
                    _check_prose_block(rel, lineno, "тело шаблона", stripped, errors)

            if not in_code and stripped.startswith("|") and stripped.endswith("|"):
                cells = [c.strip() for c in re.split(r"(?<!\\)\|", stripped)[1:-1]]
                # Ищем заглушку, которая целиком занимает две или более ячейки одной строки таблицы
                exact_ph = [c for c in cells if PLACEHOLDER_RE.fullmatch(c)]
                dups = [k for k, cnt in collections.Counter(exact_ph).items() if cnt > 1]
                if dups:
                    errors.append(
                        f"{rel}:{lineno}: одинаковая заглушка {', '.join(dups)} в разных колонках одной строки"
                    )

            rem = PLACEHOLDER_RE.sub("", line)
            if "{{" in rem or "}}" in rem:
                errors.append(f"{rel}:{lineno}: непарная или некорректная заглушка: {stripped[:80]}")
        _flush_hint()
        if rel.name == "release-checklist.md" and any(ln.startswith(">") for ln in txt.splitlines()):
            errors.append(f"{rel}: в release-checklist.md не должно быть строк подсказок '>'")

    # 4. Стоп-слова во всех .md (docs/, README, CONTRIBUTING, skill/), слова-отмычки и двойная точка после кода
    stop_targets = (
        sorted((ROOT / "docs").rglob("*.md"))
        + sorted((ROOT / "skill").rglob("*.md"))
        + [ROOT / "README.md", ROOT / "CONTRIBUTING.md"]
    )
    for f in stop_targets:
        rel_f = f.relative_to(ROOT)
        in_code = False
        for lineno, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip().startswith("```"):
                in_code = not in_code
                continue
            if in_code:
                continue
            # В CONTRIBUTING.md:13 и skill/SKILL.md:68 сами стоп-слова перечислены в кавычках как стоп-лист
            if (rel_f.name == "CONTRIBUTING.md" and "убираются" in line) or (
                rel_f.name == "SKILL.md" and "убирай канцелярит" in line
            ):
                continue
            sm = STOP_RE.findall(line)
            if sm:
                errors.append(f"{rel_f}:{lineno}: стоп-слово ({', '.join(sm)})")

    for f in md_files:
        rel_f = f.relative_to(ROOT)
        in_code = False
        table_cols: int | None = None
        for lineno, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```"):
                in_code = not in_code
                table_cols = None
                continue
            if not in_code:
                cm = CRUTCH_RE.findall(line)
                if cm:
                    errors.append(f"{rel_f}:{lineno}: слово-отмычка ({', '.join(cm)})")
                if DOUBLE_DOT_CODE_RE.search(line):
                    errors.append(f"{rel_f}:{lineno}: двойная точка после inline-кода")
            if not in_code and stripped.startswith("|"):
                if not stripped.endswith("|"):
                    errors.append(f"{f.relative_to(ROOT)}:{lineno}: незакрытая строка таблицы '|'")
                    table_cols = None
                else:
                    cells = [c for c in re.split(r"(?<!\\)\|", stripped)[1:-1]]
                    if table_cols is None:
                        table_cols = len(cells)
                    elif len(cells) != table_cols:
                        errors.append(
                            f"{f.relative_to(ROOT)}:{lineno}: в таблице {len(cells)} колонок вместо {table_cols}"
                        )
            else:
                table_cols = None

            for m in IPV4_RE.finditer(line):
                octets = [int(x) for x in m.groups()]
                prefix = line[max(0, m.start() - 25):m.start()].lower()
                if all(x <= 20 for x in octets) and any(
                    tok in prefix for tok in ("п.", "пп.", "гост")
                ):
                    continue
                if octets[:3] == [192, 0, 2]:
                    continue
                errors.append(f"{f.relative_to(ROOT)}:{lineno}: посторонний IPv4 '{m.group(0)}'")

    # 5. Эталон gost-reference.docx (формат A4, поля ГОСТ, стили OpenXML) + пробная сборка всех шаблонов через pandoc
    pandoc = shutil.which("pandoc")
    ref_doc = ROOT / "templates/gost-reference.docx"
    lua_flt = ROOT / "templates/gost-docx.lua"
    if not ref_doc.exists() or not lua_flt.exists():
        errors.append("Отсутствует templates/gost-reference.docx или templates/gost-docx.lua")
    else:
        _check_reference_styles(ref_doc, errors)

        if not pandoc:
            errors.append("pandoc не найден в PATH — проверка сборки всех 18 шаблонов обязательна")
        else:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_docx = pathlib.Path(tmpdir) / "validate_out.docx"
                for f in tmpl_files:
                    rel_t = f.relative_to(ROOT).as_posix()
                    clean = "\n".join(
                        ln for ln in f.read_text(encoding="utf-8").splitlines() if not ln.startswith(">")
                    )
                    proc = subprocess.run(
                        [
                            pandoc, "-f", "markdown", "-t", "docx",
                            f"--reference-doc={ref_doc}",
                            f"--lua-filter={lua_flt}",
                            "-o", str(out_docx),
                        ],
                        input=clean.encode("utf-8"),
                        capture_output=True,
                    )
                    if proc.returncode != 0 or proc.stderr:
                        errors.append(
                            f"{rel_t}: ошибка pandoc ({proc.returncode}): {proc.stderr.decode()}"
                        )
                        continue
                    with zipfile.ZipFile(out_docx) as zf:
                        dxml = zf.read("word/document.xml").decode("utf-8")
                        sroot_out = ET.fromstring(zf.read("word/styles.xml"))
                    style_ids = [s.attrib.get(f"{W_NS}styleId", "") for s in sroot_out.findall(f"{W_NS}style")]
                    dup_sids = [k for k, c in collections.Counter(style_ids).items() if c > 1]
                    if dup_sids:
                        errors.append(f"{rel_t}: дубликат styleId в собранном DOCX: {', '.join(dup_sids)}")
                    if "СОДЕРЖАНИЕ_СОБИРАЕТСЯ_ПРИ_КОНВЕРТАЦИИ" in dxml:
                        errors.append(f"{rel_t}: в собранном DOCX остался необработанный маркер оглавления")
                    if "<!--" in dxml:
                        errors.append(f"{rel_t}: в собранном DOCX остался HTML-комментарий")
                    if f.name != "release-checklist.md" and "Как заполнять" in dxml:
                        errors.append(f"{rel_t}: в собранном DOCX осталась подсказка 'Как заполнять'")
                    if rel_t in TOC_EXPECTED_TEMPLATES and "TOC \\o" not in dxml:
                        errors.append(f"{rel_t}: в собранном DOCX отсутствует поле автооглавления TOC \\o")

    if errors:
        return fail(errors)

    print(
        f"[OK] Проверено {len(md_files)} .md-файлов и {len(tmpl_files)} шаблонов; "
        f"SKILL.md = {len(skill_txt)} симв. (без YAML: {len(body_txt)}/8000)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
