"""What DevRoster says in a terminal about opening its screens (T-182): one place for the words,
used by ``session``, ``terminal_reopen`` and the app."""

REQUESTED = "브라우저에 DevRoster 열기를 요청했습니다."
NOT_REQUESTED = "브라우저 열기를 요청하지 못했습니다."
NO_BROWSER = "브라우저를 열지 않았습니다(--no-browser)."
APP_AGAIN = "터미널에서 devroster app을 다시 실행하면 실행 중인 화면을 엽니다."
SERVER_AGAIN = "터미널에서 서버를 다시 시작하세요."
ENTER_AGAIN = "주소가 만료되었거나 탭을 닫았으면 이 터미널에서 Enter를 누르세요(새 주소를 출력합니다)."
BY_ADDRESS = (
    "열기 파일이 브라우저가 아닌 프로그램으로 열리거나 열리지 않으면 u를 입력하고 Enter를 누르세요"
    "(키가 든 주소를 출력합니다. 터미널에 따라 그 주소가 다른 명령의 인수로 넘어갈 수 있습니다)."
)
RESTART_AGAIN = "주소가 만료되었거나 탭을 닫았으면 서버를 다시 시작하세요(이 터미널에서는 입력을 받지 않습니다)."
BUSY = (
    "새 주소를 만들지 못했습니다(다른 DevRoster가 같은 화면의 주소를 출력하는 중이거나 실행 키 폴더에 쓰지 못함). "
    "잠시 뒤 다시 시도하세요."
)
APP_BY_HAND = "터미널에서 devroster app --no-browser를 실행하면 열 주소를 출력합니다."
NOT_TERMINAL = "표준 출력이 터미널이 아니어서 열 주소를 출력하지 않았습니다."
APP_BY_ADDRESS = "열기 파일이 열리지 않으면 같은 명령에 --address를 붙여 다시 실행하세요(키가 든 주소를 출력합니다)."
APP_KEEP = (
    "앞서 출력한 주소가 아직 쓰이지 않아 새로 만들지 않았습니다. 그 주소를 쓰거나, "
    "앱을 띄운 터미널에서 Enter를 누르거나, devroster app --no-browser를 실행하세요."
)
NO_KEYS = (
    "실행 키를 둘 폴더를 안전하게 준비하지 못해 화면을 열 주소를 만들지 않았습니다. "
    "이미 실행 중인 DevRoster 창을 쓰거나, 앱을 종료한 뒤 다시 실행하세요."
)
