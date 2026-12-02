"""OAMI Streamlit 앱을 깨워 두는 스크립트.

Streamlit Community Cloud는 12시간 동안 접속이 없으면 앱을 재우고,
단순 HTTP 요청(curl, requests)으로는 앱이 실제로 깨어나지 않습니다.
브라우저에서 자바스크립트가 실행되고 웹소켓이 연결되어야 앱 프로세스가 뜨기 때문에
헤드리스 크롬(Playwright)으로 실제 방문합니다.

성공 기준:
- 앱이 잠들어 있으면 "Yes, get this app back up!" 버튼을 눌러 깨운다.
- 앱 본문이 실제로 그려지면(iframe 안의 stAppViewContainer) 성공.
- 주소가 존재하지 않거나 앱이 뜨지 않으면 0이 아닌 코드로 끝나 워크플로가 실패로 표시된다.

2026-12-02 보완:
- 수면 화면의 깨우기 버튼을 본문뿐 아니라 프레임 안에서도 찾고, 버튼을 누른 뒤에는
  앱 본문이 그려질 때까지(최대 LOAD_TIMEOUT_SEC) 기다린다. 앱이 뜬 뒤 세션 유지용으로
  DWELL_SEC 만큼 더 머문다. 실행 중 어느 단계에서 실패해도 로그를 남기고 예외로 죽지 않는다.
"""

from __future__ import annotations

import sys
import time

from playwright.sync_api import sync_playwright

APP_URL = "https://oamigmscore.streamlit.app/"
SHELL_TITLE = "Streamlit"                       # 앱이 아직 뜨지 않았을 때의 기본 제목
WAKE_BUTTON_NAME = "Yes, get this app back up!"  # 잠든 앱 화면의 깨우기 버튼
LOAD_TIMEOUT_SEC = 240                          # 잠든 앱을 깨우면 1~2분 정도 걸린다
DWELL_SEC = 15                                  # 앱이 뜬 뒤 세션을 유지하는 시간
WAKE_HINT = ("get this app back up", "gone to sleep", "is sleeping")


def log(message: str) -> None:
    print(message, flush=True)


def find_wake_button(page):
    """본문과 모든 하위 프레임에서 깨우기 버튼을 찾는다. 없으면 None."""
    for frame in list(page.frames):
        for locator in (
            frame.get_by_role("button", name=WAKE_BUTTON_NAME),
            frame.get_by_text(WAKE_BUTTON_NAME),
        ):
            try:
                if locator.count() > 0 and locator.first.is_visible():
                    return locator.first
            except Exception:
                continue
    return None


def looks_asleep(page) -> bool:
    for frame in list(page.frames):
        try:
            text = frame.inner_text("body", timeout=3000).lower()
        except Exception:
            continue
        if any(hint in text for hint in WAKE_HINT):
            return True
    return False


APP_MARKERS = ("oami", "supplier")  # 앱 본문에만 나오는 문구(소문자 비교)


def app_body_ready(page) -> bool:
    """앱 본문 컨테이너가 그려지고 앱 내용까지 나왔는지 확인한다."""
    for frame in list(page.frames):
        try:
            frame.wait_for_selector(
                '[data-testid="stAppViewContainer"], [data-testid="stApp"]',
                timeout=3_000,
            )
        except Exception:
            continue
        try:
            text = frame.inner_text("body", timeout=2_000).lower()
        except Exception:
            text = ""
        if any(marker in text for marker in APP_MARKERS):
            return True
    return False


def main() -> int:
    started = time.time()
    status = "unknown"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            context = browser.new_context(
                viewport={"width": 1280, "height": 900},
                locale="ko-KR",
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            try:
                log(f"접속: {APP_URL}")
                page.goto(APP_URL, wait_until="domcontentloaded", timeout=120_000)
                page.wait_for_timeout(8_000)

                if "errors/not_found" in page.url:
                    log(f"실패: 앱 주소를 찾을 수 없습니다. (제목: {page.title()})")
                    return 1

                wake = find_wake_button(page)
                if wake is not None:
                    log("앱이 잠들어 있습니다. 깨우기 버튼을 누릅니다.")
                    try:
                        wake.click(timeout=15_000)
                    except Exception as exc:  # noqa: BLE001
                        log(f"깨우기 클릭 실패({type(exc).__name__}), 한 번 더 시도합니다.")
                        try:
                            wake.click(timeout=15_000, force=True)
                        except Exception as exc2:  # noqa: BLE001
                            log(f"깨우기 클릭 재시도도 실패: {type(exc2).__name__}: {exc2}")
                    state = "woke-up"
                elif looks_asleep(page):
                    log("수면 화면 문구는 보이지만 버튼을 찾지 못했습니다. 잠시 기다렸다 다시 찾습니다.")
                    page.wait_for_timeout(5_000)
                    wake = find_wake_button(page)
                    if wake is not None:
                        try:
                            wake.click(timeout=15_000)
                            log("깨우기 버튼을 눌렀습니다(재시도).")
                        except Exception as exc:  # noqa: BLE001
                            log(f"깨우기 클릭 실패: {type(exc).__name__}: {exc}")
                    state = "woke-up"
                else:
                    log("수면 화면이 아닙니다. 이미 깨어 있는 상태로 보입니다.")
                    state = "already-awake"

                # 앱 본문이 그려질 때까지 기다린다 (제목이 바뀌거나 본문 컨테이너가 나타날 때까지)
                log(f"앱 화면을 기다립니다 (최대 {LOAD_TIMEOUT_SEC}초)")
                deadline = time.time() + LOAD_TIMEOUT_SEC
                body_ready = False
                while time.time() < deadline:
                    title = page.title().strip()
                    if title and title != SHELL_TITLE and app_body_ready(page):
                        body_ready = True
                        break
                    page.wait_for_timeout(3_000)

                title = page.title().strip()
                log(f"페이지 제목: {title!r}")
                log(f"현재 주소: {page.url}")
                log(f"본문 확인: {body_ready}")

                if body_ready:
                    status = state
                    log(f"성공: 앱이 깨어 있습니다. ({DWELL_SEC}초간 세션 유지)")
                    page.wait_for_timeout(DWELL_SEC * 1000)
                elif title and title != SHELL_TITLE:
                    # 제목은 앱 이름인데 본문 셀렉터를 못 찾은 경우: 예전과 같은 기준(제목)으로 성공 처리
                    status = state
                    log("경고: 앱 이름은 떴지만 본문 영역을 확인하지 못했습니다. 제목 기준으로 성공 처리합니다.")
                    page.wait_for_timeout(DWELL_SEC * 1000)
                else:
                    status = "not-rendered"
                    log(f"실패: {LOAD_TIMEOUT_SEC}초 안에 앱 화면이 뜨지 않았습니다.")
                    print("::warning::OAMI keep-alive: 앱이 깨어나지 않았습니다.")
                    return 1
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        log(f"오류: {type(exc).__name__}: {exc}")
        print(f"::warning::OAMI keep-alive 오류: {type(exc).__name__}: {exc}")
        return 1

    elapsed = round(time.time() - started, 1)
    log(f"완료: status={status}, {elapsed}초")
    print(f"::notice::OAMI keep-alive {status} ({elapsed}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
