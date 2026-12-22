"""예전 네이버 초안의 '[[직접 해 보니]]' 표시(#28)와 남은 자리표시 검사.

2026-12-22까지 n8n 네이버 초안은 사람이 경험을 채울 자리로 이 표시가 든 한 줄을 남겼다.
이제 사람 입력을 요구하지 않으므로 표시는 발행을 막지 않고, 발행할 때 보이는 글에서 뺀다.
시트의 본문은 고치지 않는다.

- 표시 변형(붙여 쓰기·전각 ［］·NBSP·이중 공백)도 같은 표시로 본다. 대괄호 하나짜리는 줄
  첫머리에 있을 때만 표시다(문장 속 '[직접 해 보니]'라는 표현은 그대로 둔다).
- 줄 첫머리(소제목·목록·인용 기호 뒤 포함)의 표시는 그 줄 전체가 사람에게 하는 요청이라 줄을
  통째로 지운다. 문장 중간의 표시는 표시만 지우고, 바로 뒤가 요청 문구면 그것도 지운다.
- 링크 글자([직접 해 보니](url)), 바로 뒤에 글자가 붙은 표현([직접 해 보니]라는), 코드 펜스 안,
  표 줄의 다른 칸은 건드리지 않는다.
- 사진 표시가 아닌 [[…]] 자리표시가 보이는 글에 남았는지(leftover_placeholders)는 네이버만 본다.
"""
from __future__ import annotations

import re

EXPERIENCE_PLACEHOLDER = "[[직접 해 보니]]"

_OPEN, _CLOSE = r"[\[［]", r"[\]］]"
_MARKER = re.compile(
    r"(?<![\[［])(?P<open>" + _OPEN + r"{1,2})\s*직\s*접\s*해\s*보\s*니\s*" + _CLOSE
    + r"{1,2}(?![\]］(가-힣A-Za-z0-9])",  # 링크 글자·붙여 쓴 표현은 표시가 아니다
)
_LINE_PREFIX = re.compile(r"\s*(?:#{1,6}\s+|[-*+>]\s+|\d+[.)]\s+)?")
# 문장 중간 표시 바로 뒤의 사람 요청(예전 초안 형식)
_HUMAN_REQUEST = re.compile(r"확인할\s*것|[가-힣]+\s*주세요")
# 사진 표시가 아닌 자리표시: 셸 조건·콜론·사진: 으로 시작하지 않고, 숫자만이 아니며, 링크가 아닌 것
_LEFTOVER = re.compile(
    _OPEN + r"{2}(?![ \t]+[-!]|:|사진:|[ \t　]*[\]］])(?!\d+"
    + _CLOSE + r")[^\]］\n]{1,40}" + _CLOSE + r"{2}(?!\()",
)
_FENCE = re.compile(r"^```.*?^```", re.S | re.M)
_INLINE_CODE = re.compile(r"`[^`\n]*`")


def _markers(line: str) -> list[re.Match[str]]:
    """표시로 볼 것: 대괄호 두 개, 또는 줄 첫머리의 대괄호 하나."""
    start = _LINE_PREFIX.match(line)
    head = start.end() if start else 0
    return [m for m in _MARKER.finditer(line)
            if len(m.group("open")) == 2 or m.start() == head]


def strip_experience_placeholder(markdown: str) -> str:
    """표시를 지운다. 줄 첫머리 표시면 그 줄과 뒤 빈 줄 하나를 없앤다."""
    if not _MARKER.search(markdown):
        return markdown
    kept: list[str] = []
    in_fence = skip_blank = False
    for line in markdown.split("\n"):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        if skip_blank and not line.strip():
            skip_blank = False
            continue
        skip_blank = False
        found = [] if in_fence else _markers(line)
        if not found:
            kept.append(line)
            continue
        cleaned = _clean_line(line, found)
        if cleaned is None:
            skip_blank = True
        else:
            kept.append(cleaned)
    return "\n".join(kept)


def _clean_line(line: str, found: list[re.Match[str]]) -> str | None:
    """None이면 줄을 통째로 지운다."""
    start = _LINE_PREFIX.match(line)
    if found[0].start() == (start.end() if start else 0):
        return None
    if line.lstrip().startswith("|"):  # 표 줄: 표시만 지우고 칸은 그대로
        return re.sub(r" {2,}", " ", _MARKER.sub("", line))
    before = line[:found[0].start()].rstrip()
    after = line[found[0].end():].strip()
    sentence = re.split(r"(?<=[.!?。])\s+", after, maxsplit=1)
    if _HUMAN_REQUEST.search(sentence[0]):
        after = sentence[1] if len(sentence) > 1 else ""
        if re.match(r"^확인할\s*것\s*[:：]", after):
            after = re.sub(r"^(?:(?:[^.!。！？?]|(?<=\d)\.(?=\d))*[?？]\s*){1,2}", "", after)
    if _markers(after):
        after = _clean_line(after, _markers(after)) or ""
    return " ".join(part for part in (before, after) if part)


def leftover_placeholders(visible_markdown: str) -> list[str]:
    """보이는 글(코드 블록·인라인 코드 제외)에 남은 [[…]] 자리표시들."""
    text = _INLINE_CODE.sub("", _FENCE.sub("", visible_markdown))
    return list(dict.fromkeys(m.group(0) for m in _LEFTOVER.finditer(text)))
