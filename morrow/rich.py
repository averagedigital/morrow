import re
from html import escape

from aiogram.types import InputRichMessage


def inline(text):
    safe = escape(text, quote=False)
    return re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", safe)


def stage_draft(text):
    return InputRichMessage(html="<tg-thinking>" + escape(text) + "</tg-thinking>")


def render(text, sources=()):
    blocks = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line:
            continue
        h = re.fullmatch(r"(#{1,3}) (.+)", line)
        if h:
            level = len(h[1])
            blocks.append(f"<h{level}>{inline(h[2])}</h{level}>")
        elif line.startswith("|") and i < len(lines) and re.fullmatch(r"[|:\s-]+", lines[i]):
            i += 1

            def cells(row, tag):
                return (
                    "<tr>"
                    + "".join(
                        f"<{tag}>{inline(c.strip())}</{tag}>"
                        for c in row.strip().strip("|").split("|")
                    )
                    + "</tr>"
                )

            rows = [cells(line, "th")]
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(cells(lines[i], "td"))
                i += 1
            blocks.append("<table bordered striped compact>" + "".join(rows) + "</table>")
        elif line.startswith("> "):
            blocks.append("<blockquote expandable>" + inline(line[2:]) + "</blockquote>")
        elif re.match(r"^(?:\d+\. |[-*] )", line):
            ordered = bool(re.match(r"^\d+\. ", line))
            pattern = r"^\d+\. " if ordered else r"^[-*] "
            items = [inline(re.sub(pattern, "", line))]
            while i < len(lines) and re.match(pattern, lines[i].strip()):
                items.append(inline(re.sub(pattern, "", lines[i].strip())))
                i += 1
            tag = "ol" if ordered else "ul"
            blocks.append(
                f"<{tag}>" + "".join("<li>" + item + "</li>" for item in items) + f"</{tag}>"
            )
        else:
            blocks.append("<p>" + inline(line) + "</p>")
    notes = []
    for source in sources[:8]:
        quote = (source.get("text") or source.get("extraction") or "").strip()
        if not quote:
            continue
        timestamp = source.get("source_message_at")
        origin = source.get("origin") or {}
        author = (
            (origin.get("sender_user") or {}).get("first_name")
            or origin.get("sender_user_name")
            or (origin.get("chat") or origin.get("sender_chat") or {}).get("title")
            if origin or source.get("forwarded")
            else source.get("name")
        )
        file = source.get("file")
        kind = "Сообщение"
        if file:
            mime = file[0]
            kind = (
                "Фото"
                if mime.startswith("image/")
                else "Голосовое"
                if source.get("direct_voice")
                else "Вложение"
            )
        label = [escape(kind)]
        if author:
            label.append(escape(author))
        if isinstance(timestamp, (int, float)):
            label.append(f'<tg-time unix="{int(timestamp)}" format="d">дата</tg-time>')
        notes.append("<p><b>" + " · ".join(label) + "</b></p><p>" + escape(quote[:500]) + "</p>")
    if notes:
        blocks.append("<details><summary>Источники</summary>" + "".join(notes) + "</details>")
    return InputRichMessage(html="".join(blocks), skip_entity_detection=True)
