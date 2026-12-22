"""#28: 네이버 '[[직접 해 보니]]' 사람 입력 요구를 없앤다.

- 표시가 남아 있어도 발행을 막지 않는다. 다른 차단(상태·본문·3,000자·품질 점수·재검증)은 그대로다.
- 예전 초안에 남은 표시 줄은 블로그에 올리지 않는다(strip_experience_placeholder) —
  그래서 3,000자도 표시 줄을 뺀 글자로 센다.
"""
from __future__ import annotations

from src.domain.entities.post import Post, body_fingerprint
from src.domain.services.experience_marker import (
    EXPERIENCE_PLACEHOLDER,
    strip_experience_placeholder,
)
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus

BODY = "## 본문\n" + "가" * 3000
MARKER_LINE = f"{EXPERIENCE_PLACEHOLDER} 이 글의 방법을 해 보고 답해 주세요. 확인할 것: 됐나요?"


def _pending(body: str = BODY, score: int = 85, **kw: object) -> Post:
    return Post(row_index=5, keyword="OAuth 개념", status=PostStatus.PENDING,
                content=PostContent(title="제목", body_markdown=body), quality_score=score,
                **kw)  # type: ignore[arg-type]


class TestExperienceMarkerDoesNotBlock:
    def test_표시가_남아_있어도_발행_불가_사유가_없다(self):
        post = _pending(body=BODY + "\n\n" + MARKER_LINE)

        assert post.publish_blockers() == []
        assert post.is_publishable()

    def test_수정_발행도_표시로_막지_않는다(self):
        post = _pending(body=BODY + "\n\n" + MARKER_LINE, entry_id="223")
        post.status = PostStatus.REVISION_PENDING

        assert post.revision_blockers() == []


class TestOtherBlockersKept:
    def test_품질_점수_미달은_그대로_막는다(self):
        assert any("품질 점수" in r for r in _pending(score=69).publish_blockers())

    def test_3000자_미만은_그대로_막는다(self):
        assert any("최소 3000자" in r for r in _pending(body="## 본문\n짧음").publish_blockers())

    def test_발행대기가_아니면_그대로_막는다(self):
        post = _pending()
        post.status = PostStatus.HOLD
        assert any("발행대기 상태가 아님" in r for r in post.publish_blockers())

    def test_검증_뒤_고친_본문은_그대로_재검증을_요구한다(self):
        post = _pending(verified_body_hash=body_fingerprint("## 다른 본문\n" + "나" * 3000))
        assert any("재검증" in r for r in post.publish_blockers())

    def test_표시_줄은_3000자에_넣지_않는다(self):
        """표시 줄로만 3,000자를 넘긴 글은 블로그에 3,000자가 안 올라가므로 막는다."""
        short = "## 본문\n" + "가" * (3000 - len("## 본문\n") - 10)
        post = _pending(body=short + "\n\n" + MARKER_LINE)

        assert len(post.content.body_markdown) >= 3000  # type: ignore[union-attr]
        assert any("최소 3000자" in r for r in post.publish_blockers())


class TestStripExperiencePlaceholder:
    def test_표시가_든_줄만_지운다(self):
        body = "## 소제목\n\n문단.\n\n" + MARKER_LINE + "\n\n## 자주 묻는 질문\n\n답."

        assert strip_experience_placeholder(body) == (
            "## 소제목\n\n문단.\n\n## 자주 묻는 질문\n\n답."
        )

    def test_표시가_없으면_그대로(self):
        assert strip_experience_placeholder(BODY) == BODY

    def test_빈_본문(self):
        assert strip_experience_placeholder("") == ""


class TestMarkerVariants:
    """독립 리뷰 #2: 표시 변형도 지우고, 같은 줄의 다른 문장은 남긴다."""

    def test_변형_표시도_사람_요청_문구와_함께_지운다(self):
        for marker in ("[[직접해보니]]", "[[ 직접 해 보니 ]]", "[직접 해 보니]",
                       "［［직접 해 보니］］", "[[직접 해  보니]]"):
            body = f"문단.\n\n{marker} 해 보고 답해 주세요. 확인할 것: 됐나요?\n\n다음."
            assert strip_experience_placeholder(body) == "문단.\n\n다음.", marker

    def test_문장_중간_표시는_표시만_지우고_앞뒤_문장을_남긴다(self):
        assert strip_experience_placeholder("앞 문장. [[직접 해 보니]] 뒤 문장.") == (
            "앞 문장. 뒤 문장."
        )

    def test_표시_뒤가_사람_요청이면_앞_문장만_남긴다(self):
        body = "앞 문장. [[직접 해 보니]] 해 본 결과를 적어 주세요."
        assert strip_experience_placeholder(body) == "앞 문장."


    def test_소제목_목록_기호만_남으면_줄을_없앤다(self):
        assert strip_experience_placeholder("## [[직접 해 보니]]\n본문\n\n## 다음") == (
            "본문\n\n## 다음"
        )
        assert strip_experience_placeholder("- 항목\n- [[직접 해 보니]] 답해 주세요\n- 셋") == (
            "- 항목\n- 셋"
        )


class TestLineStartMarker:
    """재리뷰 N2: 줄 첫머리 표시는 뒤 문구가 무엇이든 줄 전체가 사람 요청이다."""

    def test_요청_문구가_휴리스틱_밖이어도_줄을_지운다(self):
        for tail in ("결과를 알려 주세요.", "느낀 점을 남겨 주세요.", "결과를 입력해 주세요.",
                     "경험을 작성해 주세요.", "내용을 확인해 주세요.", "(질문 1) (질문 2)"):
            body = f"문단.\n\n{EXPERIENCE_PLACEHOLDER} 이 글의 방법을 해 보고 {tail}\n\n다음."
            assert strip_experience_placeholder(body) == "문단.\n\n다음.", tail

    def test_소제목_목록_인용_뒤_첫머리도_줄을_지운다(self):
        for prefix in ("## ", "- ", "> ", "1. "):
            body = f"가.\n{prefix}{EXPERIENCE_PLACEHOLDER} 결과를 알려 주세요.\n나."
            assert strip_experience_placeholder(body) == "가.\n나.", prefix


class TestMarkerLookalikesUntouched:
    """재리뷰 N3: 표시처럼 보이는 진짜 글은 건드리지 않는다."""

    def test_링크_글자는_그대로(self):
        body = "자세한 내용은 [직접 해 보니](https://example.com/a)에서 확인하세요."
        assert strip_experience_placeholder(body) == body

    def test_대괄호_하나는_줄_첫머리가_아니면_그대로(self):
        body = "글에서는 [직접 해 보니]라는 표현을 쓰지 않습니다."
        assert strip_experience_placeholder(body) == body

    def test_표시_바로_뒤에_글자가_붙으면_표현으로_보고_그대로(self):
        body = "[직접 해 보니]라는 표현은 쓰지 않습니다."
        assert strip_experience_placeholder(body) == body

    def test_코드_펜스_안은_그대로(self):
        body = f"```\nprint('{EXPERIENCE_PLACEHOLDER}')\n```"
        assert strip_experience_placeholder(body) == body

    def test_표_줄은_표시만_지운다(self):
        assert strip_experience_placeholder(f"| a | {EXPERIENCE_PLACEHOLDER} 확인할 것 | b |") == (
            "| a | 확인할 것 | b |"
        )


class TestLeftoverPlaceholderBlocks:
    """사진 표시가 아닌 [[…]] 자리표시가 보이는 글에 남으면 막는다 — 네이버만(재리뷰 N3)."""

    def _strict(self, extra: str) -> list[str]:
        return _pending(body=BODY + "\n\n" + extra).publish_blockers(strict_placeholders=True)

    def test_다른_자리표시가_남으면_막는다(self):
        assert any("자리표시" in r for r in self._strict("[[여기에 사례]] 넣기"))

    def test_전각_자리표시도_막는다(self):
        assert any("자리표시" in r for r in self._strict("［［사례］］"))

    def test_사진_표시와_코드_블록_안의_대괄호는_막지_않는다(self):
        extra = '[[사진:a1.jpg]]\n\n```bash\nif [[ -f "$x" ]]; then echo ok; fi\n```'
        assert self._strict(extra) == []

    def test_진짜_글의_대괄호_표기는_막지_않는다(self):
        for extra in ("공식 문서[[1]]에서 확인했어요.", "[[Settings]](https://example.com) 화면",
                      "grep의 [[:digit:]] 클래스", "빈 [[]] 표시", "조건은 [[ -n $x ]]로 씁니다."):
            assert self._strict(extra) == [], extra

    def test_티스토리_기본_검사는_자리표시로_막지_않는다(self):
        assert _pending(body=BODY + "\n\n[[TODO]]").publish_blockers() == []

    def test_인라인_코드_안의_대괄호는_막지_않는다(self):
        assert self._strict("링크는 `[[노트 이름]]`처럼 써요.") == []

    def test_수정_발행도_같은_규칙(self):
        post = _pending(body=BODY + "\n\n[[TODO]]", entry_id="223")
        post.status = PostStatus.REVISION_PENDING
        assert any("자리표시" in r for r in post.revision_blockers(strict_placeholders=True))
        assert post.revision_blockers() == []

    def test_앞_공백이_있는_자리표시도_막는다(self):
        for extra in ("[[ 여기에 사례 ]]", "［［　노트 이름］］", "[[TODO]]"):
            assert any("자리표시" in r for r in self._strict(extra))


class TestMarkerSentenceBoundaries:
    def test_겹괄호를_부분_제거하지_않는다(self):
        for suffix in ("라는 표현", "(https://example.com)"):
            body = f"본문 {EXPERIENCE_PLACEHOLDER}{suffix}"
            assert strip_experience_placeholder(body) == body

    def test_요청이_뒤에_있어도_정상_문장은_보존한다(self):
        body = f"앞. {EXPERIENCE_PLACEHOLDER} 본문입니다. 설정을 확인해 주세요."
        assert strip_experience_placeholder(body) == "앞. 본문입니다. 설정을 확인해 주세요."

    def test_사람에게_보낸_요청만_제거한다(self):
        for request in ("결과를 알려 주세요.", "느낀 점을 남겨 주세요."):
            body = f"앞. {EXPERIENCE_PLACEHOLDER} {request} 뒤."
            assert strip_experience_placeholder(body) == "앞. 뒤."

    def test_요청_뒤_확인_질문까지_지운다(self):
        body = f"앞. {EXPERIENCE_PLACEHOLDER} 해 보고 답해 주세요. 확인할 것: 됐나요?"
        assert strip_experience_placeholder(body) == "앞."
        assert strip_experience_placeholder(body + " 정상 문장.") == "앞. 정상 문장."

    def test_연속_확인_질문_뒤_평서문을_보존한다(self):
        body = (f"앞. {EXPERIENCE_PLACEHOLDER} 해 보고 답해 주세요. "
                "확인할 것: 됐나요? 몇 분 분량까지 됐나요? 뒤 문장입니다.")
        assert strip_experience_placeholder(body) == "앞. 뒤 문장입니다."

    def test_세번째_정상_질문은_보존한다(self):
        body = (f"앞. {EXPERIENCE_PLACEHOLDER} 해 보고 답해 주세요. "
                "확인할 것: 됐나요? 몇 분 걸렸나요? 왜 중요할까요? 본문입니다.")
        assert strip_experience_placeholder(body) == "앞. 왜 중요할까요? 본문입니다."

    def test_소수점이_있는_확인_질문도_제거한다(self):
        body = (f"앞. {EXPERIENCE_PLACEHOLDER} 해 보고 답해 주세요. "
                "확인할 것: 버전 3.1인가요? 무료인가요? 본문입니다.")
        assert strip_experience_placeholder(body) == "앞. 본문입니다."
