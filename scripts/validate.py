#!/usr/bin/env python3
"""Автоматическая проверка инвариантов репозитория gost-doc-templates."""

import collections
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Существительное «данные» допустимо; отфильтровываем указательное местоимение «данный» и канцелярит.
STRICT_STOPWORDS = [
    "является", "являются", "представляет собой", "представляют собой",
    "в рамках", "в целях", "данный", "данная", "данное",
    "данного", "данной", "данном", "указанный", "указанная", "указанное",
    "указанных", "указанного", "указанной",
]
STOP_RE = re.compile(r"\b(" + "|".join(STRICT_STOPWORDS) + r")\b", re.IGNORECASE)
LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
PLACEHOLDER_RE = re.compile(r"\{\{[А-ЯЁA-Z0-9_]+\}\}")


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
        for lineno, line in enumerate(txt.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```"):
                in_code = not in_code
            if not in_code and line.startswith(">"):
                if not prev_gt and "**Как заполнять.**" not in line:
                    errors.append(f"{rel}:{lineno}: блок '>' не начинается с '> **Как заполнять.**'")
                if re.search(r"\{\{[^{}]+\}\}", line):
                    errors.append(f"{rel}:{lineno}: заглушка {{{{...}}}} внутри строки пояснения '>'")
                sm = STOP_RE.findall(line)
                if sm:
                    errors.append(f"{rel}:{lineno}: стоп-слово в пояснении ({', '.join(sm)})")
                prev_gt = True
            else:
                prev_gt = False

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
            if rel.name != "release-checklist.md" and ("{{" in rem or "}}" in rem):
                errors.append(f"{rel}:{lineno}: непарная или некорректная заглушка: {stripped[:80]}")

    # 4. Стоп-слова в docs/ и корневом README.md, целостность таблиц и проверка IPv4 адресов
    stop_targets = sorted((ROOT / "docs").rglob("*.md")) + [ROOT / "README.md"]
    for f in stop_targets:
        for lineno, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            sm = STOP_RE.findall(line)
            if sm:
                errors.append(f"{f.relative_to(ROOT)}:{lineno}: стоп-слово ({', '.join(sm)})")

    for f in md_files:
        in_code = False
        table_cols: int | None = None
        for lineno, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```"):
                in_code = not in_code
                table_cols = None
                continue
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
                    tok in prefix for tok in ("п.", "пп.", "гост", "и ")
                ):
                    continue
                if octets[:3] == [192, 0, 2]:
                    continue
                errors.append(f"{f.relative_to(ROOT)}:{lineno}: посторонний IPv4 '{m.group(0)}'")

    # 5. Эталон gost-reference.docx (формат A4 и поля ГОСТ) + пробная сборка всех шаблонов через pandoc
    pandoc = shutil.which("pandoc")
    ref_doc = ROOT / "templates/gost-reference.docx"
    lua_flt = ROOT / "templates/gost-docx.lua"
    if not ref_doc.exists() or not lua_flt.exists():
        errors.append("Отсутствует templates/gost-reference.docx или templates/gost-docx.lua")
    else:
        with zipfile.ZipFile(ref_doc) as zf:
            ref_doc_xml = zf.read("word/document.xml").decode("utf-8")
        if "pgSz" not in ref_doc_xml or "pgMar" not in ref_doc_xml:
            errors.append("В templates/gost-reference.docx отсутствуют параметры листа A4 (pgSz) и полей ГОСТ (pgMar)")

        if pandoc:
            with tempfile.TemporaryDirectory() as tmpdir:
                out_docx = pathlib.Path(tmpdir) / "validate_out.docx"
                for f in tmpl_files:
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
                            f"{f.relative_to(ROOT)}: ошибка pandoc ({proc.returncode}): {proc.stderr.decode()}"
                        )

    if errors:
        return fail(errors)

    print(
        f"[OK] Проверено {len(md_files)} .md-файлов и {len(tmpl_files)} шаблонов; "
        f"SKILL.md = {len(skill_txt)} симв. (без YAML: {len(body_txt)}/8000)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
