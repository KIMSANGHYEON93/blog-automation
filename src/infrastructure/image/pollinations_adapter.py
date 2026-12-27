"""PollinationsAdapter — ImageGenerationPort implementation using Pollinations.ai."""
from __future__ import annotations

import hashlib
import logging
import urllib.parse
from contextvars import ContextVar

import requests

from src.domain.ports.image_generation_port import ImageGenerationPort
from src.domain.value_objects.image_prompt import ImagePrompt
from src.infrastructure.image.free_image_interval import FreeImageInterval

logger = logging.getLogger(__name__)
FREE_INTERVAL = FreeImageInterval()
_route: ContextVar[str] = ContextVar("pollinations_route", default="")


class _HeaderWarningFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        route = _route.get()
        if (route and record.levelno == logging.WARNING
                and record.msg == "Failed to parse headers (url=%s): %s"):
            record.msg = "Pollinations %s 응답 헤더 파싱 경고"
            record.args = (route,)
            record.exc_info = record.exc_text = record.stack_info = None
        return True


# 헤더 파싱 위치는 urllib3 1.26에서 connectionpool, 2.x에서 connection이다.
for _name in ("urllib3.connectionpool", "urllib3.connection"):
    logging.getLogger(_name).addFilter(_HeaderWarningFilter())

_BASE_URL = "https://gen.pollinations.ai/image"
# 키 없는 대체 주소. 402만으로 잔액이나 한도 상태를 알 수 없다.
# (2026-10-08~14 네이버 사진 전부 402, 무료 주소는 정상 응답 실측)
_FREE_URL = "https://image.pollinations.ai/prompt"
_FALLBACK_STATUSES = {401, 402, 403}
_DEFAULT_MODEL = "flux"
_MIN_IMAGE_BYTES = 1024


class ImageFetchError(RuntimeError):
    """사진을 받지 못했다. code는 대시보드·알림에 보이는 짧은 오류 코드(#20):
    HTTP 상태('402') 또는 '시간 초과'·'연결 실패'·'이미지 아님'·'이미지 크기 이상'."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def safe_photo_error(exc: Exception) -> str:
    """로그 및 사진 점검 기록에는 고정 문구와 HTTP 상태만 허용한다."""
    if isinstance(exc, ImageFetchError) and isinstance(exc.code, str):
        code = exc.code
        if code in {"시간 초과", "연결 실패", "이미지 아님", "이미지 크기 이상",
                    "HTTP 오류", "요청 간격"}:
            return code
        if len(code) == 3 and code.isascii() and code.isdigit() and 400 <= int(code) <= 599:
            return code
    return "사진 요청 오류"


def fetch_image(
    prompt: str, api_key: str = "", seed: int = 0,
    width: int = 1024, height: int = 576, model: str = _DEFAULT_MODEL, *, retry_free: bool = False,
) -> tuple[bytes, str]:
    """이미지 바이트와 받은 주소. 인증 경로의 401·402·403은 키 없는 주소로 한 번 더.

    실패는 ImageFetchError(RuntimeError 하위 — 오류 코드를 담는다).
    """
    query = f"width={width}&height={height}&seed={seed}&model={model}"
    encoded = urllib.parse.quote(prompt, safe="")
    attempts: list[tuple[str, dict[str, str]]] = []
    if api_key:
        attempts.append((f"{_BASE_URL}/{encoded}?{query}",
                         {"Authorization": f"Bearer {api_key}"}))
    attempts.append((f"{_FREE_URL}/{encoded}?{query}&nologo=true", {}))
    if retry_free:
        attempts.append(attempts[-1])
    for i, (url, headers) in enumerate(attempts):
        route = "인증 경로" if headers else "키 없는 대체 경로"
        if not headers and not FREE_INTERVAL.acquire():
            raise ImageFetchError("요청 간격", "무료 사진 요청 차례를 확보하지 못했습니다")
        # requests 예외에는 프롬프트가 들어간 요청 주소가 포함될 수 있다.
        token = _route.set(route)
        try:
            resp = requests.get(url, headers=headers, timeout=120)
            resp.raise_for_status()
        except requests.HTTPError as e:
            status = getattr(e.response, "status_code", 0)
            if not isinstance(status, int) or not 400 <= status <= 599:
                raise ImageFetchError("HTTP 오류", f"Pollinations {route} HTTP 오류") from None
            if headers and status in _FALLBACK_STATUSES:
                logger.warning("Pollinations 인증 경로 HTTP %s — 키 없는 대체 경로 시도", status)
                continue
            logger.warning("Pollinations %s HTTP %d", route, status)
            if not headers and status == 402:
                if i + 1 < len(attempts):
                    continue
                raise ImageFetchError("요청 간격", f"Pollinations {route} HTTP 402") from None
            raise ImageFetchError(str(status), f"Pollinations {route} HTTP {status}") from None
        except requests.Timeout:
            raise ImageFetchError("시간 초과", f"Pollinations {route} 시간 초과") from None
        except requests.RequestException:
            raise ImageFetchError("연결 실패", f"Pollinations {route} 연결 실패") from None
        except Exception:
            raise ImageFetchError("사진 요청 오류", f"Pollinations {route} 요청 오류") from None
        finally:
            _route.reset(token)
        content_type = resp.headers.get("content-type", "")
        if not isinstance(content_type, str) or not content_type.lower().startswith("image/"):
            raise ImageFetchError("이미지 아님", f"Pollinations {route} 이미지 아님")
        if len(resp.content) < _MIN_IMAGE_BYTES:
            raise ImageFetchError(
                "이미지 크기 이상", f"이미지 크기 비정상: {len(resp.content)} bytes",
            )
        return resp.content, url
    raise RuntimeError("Pollinations 요청 주소 없음")  # 도달 불가 — attempts는 항상 1개 이상


class PollinationsAdapter(ImageGenerationPort):
    """무료 주소는 IP당 45초에 한 장. 썸네일 명령은 공용 50초 간격을 기다린다."""

    def __init__(self, api_key: str = "", model: str = _DEFAULT_MODEL):
        self._api_key = api_key
        self._model = model

    def generate(self, prompt: ImagePrompt) -> str:
        """Pollinations API로 이미지 생성. 성공 시 이미지 URL 반환."""
        if not prompt.is_valid():
            raise ValueError("유효하지 않은 프롬프트")

        # 프롬프트 기반 deterministic seed (같은 프롬프트 → 같은 이미지)
        # API seed 범위: 0 ~ 2,147,483,647 (int32 max)
        seed = int(hashlib.md5(prompt.prompt.encode()).hexdigest()[:8], 16) & 0x7FFFFFFF

        logger.info(f"Pollinations 이미지 생성 요청: model={self._model}, seed={seed}")
        data, image_url = fetch_image(prompt.prompt, self._api_key, seed, model=self._model)
        logger.info(f"Pollinations 이미지 생성 완료: {len(data)} bytes, seed={seed}")
        # 받은 주소를 그대로 쓴다 — 무료 주소로 받았으면 무료 주소(키 주소는 방문자가 못 연다)
        return image_url
