# Advanced RAG 학생 실습

Chapter 01~10의 실습 코드는 이 공개 저장소에 있습니다. `instructor-starter-kit` 이름은 기존 실습 경로와의 호환성을 위해 유지합니다. 강의안은 별도 제공됩니다. 강의안의 Private 저장소 Fork 및 강사용 Kit 안내 대신 이 공개 저장소를 Fork하여 사용하세요.

## 준비 (Windows PowerShell)

GitHub에서 `GilbertMoon/ai-agent-practice`를 Fork하고, 자신의 Fork를 Clone한 뒤 저장소 루트에서 실행합니다. Python 3.12와 Node.js/npm이 필요합니다.

```powershell
Set-Location practice/advanced-rag/instructor-starter-kit
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r ../../../book/lessons/advanced-rag/requirements-labs.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest -q
npm ci
npm run build
```

각 터미널에서 Starter Kit 폴더의 `.\.venv\Scripts\Activate.ps1`을 실행하여 가상환경을 활성화하거나 위 Python 실행 파일을 사용하세요. 장별 코드는 `book/lessons/advanced-rag/chapter01`부터 `chapter10`에 있습니다. 기존 강의의 상대 경로를 유지합니다.

## 오프라인 실행

```powershell
$env:LIVE_ENABLED = '0'
.\.venv\Scripts\python.exe -m uvicorn api.index:app --host 127.0.0.1 --port 8000
# 다른 터미널에서 같은 Starter Kit 폴더로 이동
npm run dev
```

`http://127.0.0.1:8000/api/health`에서 API를 확인합니다. Vite는 `/api`를 로컬 API로 전달합니다. Chapter 01 fixture는 해당 장 폴더에서 `python fixture_rag.py --evaluate`로 실행합니다. Chapter 09 MCP는 `python lesson24_mcp_client.py`, Chapter 10 API는 해당 폴더에서 `python -m uvicorn lesson25_api:app --host 127.0.0.1 --port 8025`로 실행합니다. 활성화된 Python 3.12 가상환경을 사용하세요.

제공된 데이터는 합성 실습 자료이며 실제 안전 판단에 사용하면 안 됩니다. 실제 PDF, LIVE API, 데이터베이스 쓰기, LangSmith 전송 및 배포는 별도 승인과 설정이 필요합니다. 실제 자격 증명은 저장소에 커밋하지 마세요. `.env.example`은 빈 설정 예시입니다. 의존성 고지와 PDF 파서의 라이선스는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)를 참고하세요.
