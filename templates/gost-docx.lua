-- Lua-фильтр Pandoc для сборки документов по ГОСТ Р 2.105-2019 и ЕСПД:
-- 1. Превращает горизонтальные разделители `---` в разрывы страниц Word вместо серых полос <v:rect>.
-- 2. Исключает предтекстовые заголовки (Титульный лист, Лист регистрации изменений, Аннотация, Содержание)
--    из автособираемого оглавления, переводя их в стиль TOCHeading (outlineLvl=9).
-- 3. Подставляет на место маркера {{СОДЕРЖАНИЕ_СОБИРАЕТСЯ_ПРИ_КОНВЕРТАЦИИ}} сложное поле оглавления Word
--    (TOC \o "2-4" \h \z \u с флагом w:dirty="true") для разделов ##, подразделов ### и пунктов ####.

local PRETEXT_HEADERS = {
  ["Титульный лист"] = true,
  ["Лист регистрации изменений"] = true,
  ["Аннотация"] = true,
  ["Содержание"] = true,
}

function HorizontalRule()
  if FORMAT:match("docx") then
    return pandoc.RawBlock("openxml", '<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
  end
end

function Header(el)
  if FORMAT:match("docx") and el.level == 2 then
    local title = pandoc.utils.stringify(el):gsub("^%s+", ""):gsub("%s+$", "")
    if PRETEXT_HEADERS[title] then
      return pandoc.Div({ pandoc.Para(el.content) }, pandoc.Attr(el.identifier, {}, { ["custom-style"] = "TOC Heading" }))
    end
  end
end

function Para(el)
  if FORMAT:match("docx") then
    local text = pandoc.utils.stringify(el)
    if text == "{{СОДЕРЖАНИЕ_СОБИРАЕТСЯ_ПРИ_КОНВЕРТАЦИИ}}" then
      return pandoc.RawBlock(
        "openxml",
        '<w:p>' ..
        '<w:r><w:fldChar w:fldCharType="begin" w:dirty="true"/></w:r>' ..
        '<w:r><w:instrText xml:space="preserve"> TOC \\o &quot;2-4&quot; \\h \\z \\u </w:instrText></w:r>' ..
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>' ..
        '<w:r><w:t>Обновите поле оглавления в Word (Правая кнопка мыши — Обновить поле или Ctrl+A, затем F9)</w:t></w:r>' ..
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>' ..
        '</w:p>'
      )
    end
  end
end
