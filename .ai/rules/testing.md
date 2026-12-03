# 검증

- 전체 테스트: `.venv/bin/python -m pytest -q -p no:cacheprovider`
- 브라우저 테스트는 `AGENT_DEV_TEST_PLAYWRIGHT_MODULE`(Playwright 모듈 경로)과 `AGENT_DEV_TEST_BROWSER_EXECUTABLE`(Chrome 실행 파일)을 지정해야 실행되고, 없으면 건너뛴다. 화면을 바꿨다면 지정해서 실행한다.
- 커버리지: `python -m pytest -q -n auto --dist loadgroup --cov --cov-report=`(코어 수만큼 병렬, 워커 수는 `PYTEST_XDIST_AUTO_NUM_WORKERS`로 줄임) 뒤 `python scripts/coverage_floor.py`(`ci_local.py`의 tests 단계가 둘 다 실행). 인자 없는 `pytest`는 지금처럼 순차로 돈다. 병렬에서 같이 돌 수 없는 테스트는 원인을 고치고, 진짜 공유 자원이면 `@pytest.mark.xdist_group("serial-<자원>")`. 하한(`tests/coverage_floor.json`)은 올리기만 하고, 내려야 하면 이유를 먼저 알린다.
- lint는 `ruff check agent_dev tests scripts`, 타입 검사는 `python scripts/pyright_baseline.py`(agent_dev 전체를 Linux·Darwin·Windows 플랫폼으로 각각 검사해 `tests/pyright_baseline.json` 기준선과 비교, 오류는 줄어들기만)를 실행한다. 줄면 `--update`로 기준선을 낮추고, 늘리는 손 편집은 PR에 이유를 적는다. 타입 억제 주석은 줄 끝 `# type: ignore[...]`·`# pyright: ignore[...]`만, 정해진 목록(tests/test_pyright_baseline.py)에 있는 것만 쓰고, `@typing.no_type_check`는 쓰지 않는다. 도구 버전은 `pyproject.toml`의 `ci` 묶음에 고정되어 있고, 올릴 때는 그 묶음만 바꾼다(pyright를 올리거나 기준선에 있는 파일을 옮기면 `--show` 출력으로 기준선을 바꾸고 PR에서 차이를 검토).
- 파일·프로세스 입출력은 항상 `encoding="utf-8"`을 지정한다(Windows 기본 인코딩 때문). `tests/test_text_encoding.py`가 이를 검사한다.
- CI는 Linux·macOS·Windows에서 돈다. 경로 구분자, 줄바꿈, 소켓 동작이 플랫폼마다 다를 수 있음을 고려한다.
- 강제 종료 뒤 재시작 테스트는 `tests/test_crash_recovery.py`에 두고 `tests/crash_harness.py`의 `Child`로만 자식을 띄운다(허용 목록 환경, 제품 코드 훅 없음, 지점 도달 표식 단언 필수, 고정 sleep 금지, 재시작은 부모 프로세스에서). 자세한 규칙은 `CONTRIBUTING.md`의 "크래시 테스트를 쓸 때".
- 실행하지 못한 검증은 실행하지 못했다고 이유와 함께 적는다.
- 새 AI 입력 경로(외부 텍스트가 프롬프트로 들어가는 곳)나 새 러너를 더하면 권한 지문 차등 사례를 추가한다(깨끗한/인젝션 입력의 지문이 같고 각자 표식만 도달). 경로별 사례는 `tests/test_prompt_injection_paths.py`, 실제 실행 경로(`runtime.execute`가 러너를 직접 만드는 경우)를 거쳐야 하는 사례는 `tests/test_prompt_injection_runs.py`에 두고, 공용 도우미는 `tests/injection_fixtures.py`를 쓴다.
