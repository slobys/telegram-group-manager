"""Render a small, non-interactive subset of model markup as Telegram entities."""

import re

HEADING = re.compile(r"^#{1,6}[ \t]+(.+)$")
BULLET = re.compile(r"^[-*+•][ \t]+(?=\S)")
STEP = re.compile(r"^\d{1,2}[.)、）](?:[ \t]+|(?=\*\*|[\u3400-\u9fff]))(?=\S)")
INLINE = re.compile(
    r"(?<!`)`(?P<code>[^`\n]+)`(?!`)"
    r"|(?<!\*)\*\*(?P<bold>[^\s*](?:[^*]*?[^\s*])?)\*\*(?!\*)"
)
CODE = re.compile(r"`([^`]+)`")
MAX_ENTITIES = 80


def units(text):
    # Telegram counts UTF-16 code units, including the emoji in the bot's prefix.
    return len(text.encode("utf-16-le")) // 2


def render(prefix, source, rich=True):
    """Return visible text and non-overlapping bold/code spans. Never interpret links or HTML."""
    parts, entities = [prefix], []
    offset = units(prefix)

    def emit(text, kind=None):
        nonlocal offset
        if not text:
            return
        parts.append(text)
        length = units(text)
        if rich and kind and text.strip() and len(entities) < MAX_ENTITIES:
            leading = units(text) - units(text.lstrip())
            entities.append({"type": kind, "offset": offset + leading, "length": units(text.strip())})
        offset += length

    def inline(line, heading):
        normal = "bold" if heading else None
        cursor = 0
        for token in INLINE.finditer(line):
            emit(line[cursor : token.start()], normal)
            if token["code"] is not None:
                emit(token["code"], "code")
            else:
                # Telegram forbids nesting code inside bold. Split emphasis at each code span.
                for index, piece in enumerate(CODE.split(token["bold"])):
                    emit(piece, "code" if index % 2 else "bold")
            cursor = token.end()
        emit(line[cursor:], normal)

    blank = first = True
    for raw in source.splitlines():
        line = raw.strip()
        if not line or line in ("---", "***", "___"):
            blank = True
            continue
        heading = HEADING.match(line)
        step = STEP.match(line)
        bullet = BULLET.match(line)
        if first:
            if (heading or step or bullet) and prefix.endswith(" · "):
                parts[0] = prefix.removesuffix(" · ") + "\n\n"
                offset = units(parts[0])
        else:
            emit("\n\n" if blank or heading or step else "\n")
        if heading:
            line = heading[1]
        elif bullet:
            emit("• ")
            line = line[bullet.end() :]
        inline(line, heading is not None)
        first = blank = False
    if first:
        return "", []
    return "".join(parts), entities
