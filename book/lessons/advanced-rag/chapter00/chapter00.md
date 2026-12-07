# Chapter 00 — Advanced RAG 사전 준비 (v1.2 · 2026-12-07)

Windows PowerShell 기준 · 정규 강의 시작 전 완료. [공개 원본](https://github.com/GilbertMoon/ai-agent-practice). Private 강의안 저장소는 필요하지 않다. 각 명령은 한 줄씩 실행하고 실패하면 다음 단계로 넘어가지 않는다. 예시 출력은 실행하지 않는다.

## STEP 01 — 개인 Fork, Clone 및 로컬 환경

### 01-1. 도구 확인

[Python](https://www.python.org/downloads/), [Node.js](https://nodejs.org/), [Git](https://git-scm.com/), [GitHub CLI](https://cli.github.com/)를 설치한다. Python 3.12 및 강사가 지정한 Node 버전을 사용한다. 설치 후 새 PowerShell을 연다.

```powershell
py -3.12 --version
node --version
npm.cmd --version
git --version
gh --version
```

### 01-2. 개인 Fork 및 Clone

본인의 GitHub 계정으로 로그인한다. 작업 폴더는 예시 C:\dev이며 다른 폴더도 가능하다.

```powershell
New-Item -ItemType Directory -Path C:\dev -Force
Set-Location C:\dev
gh auth login
gh auth status
$studentId = gh api user --jq .login
Test-Path -LiteralPath 'ai-agent-practice'
```

로그인되어 있다면 gh auth login은 생략 가능하다. GitHub.com 및 본인 계정을 선택한다. Test-Path가 False이면 다음을 실행한다.

```powershell
gh repo fork GilbertMoon/ai-agent-practice --clone=true
Set-Location ai-agent-practice
```

True이면 기존 폴더를 삭제하지 않는다. 아래 대체 경로를 사용한다. 이미 개인 Fork가 있으면 fork 명령은 생략한다.

```powershell
gh repo fork GilbertMoon/ai-agent-practice --clone=false
Test-Path -LiteralPath 'ai-agent-practice-advanced'
```

새 폴더도 False일 때만 실행한다.

```powershell
gh repo clone "$studentId/ai-agent-practice" ai-agent-practice-advanced
Set-Location ai-agent-practice-advanced
```

두 경로 중 하나를 완료한 뒤 확인한다.

```powershell
git remote -v
git rev-parse HEAD
Get-Location
```

origin은 본인 Fork, upstream은 GilbertMoon/ai-agent-practice여야 한다. upstream이 없을 때만 다음 명령을 실행한다.

```powershell
git remote add upstream https://github.com/GilbertMoon/ai-agent-practice.git
```

origin이 다르면 중단하고 강사에게 문의한다. 개인 Fork URL과 시작 SHA를 기록한다.

### 01-3. 로컬 환경 설치 및 검증

개인 Fork 루트에서 실행한다. 이미 .venv가 있다면 재생성하지 말고 강사와 확인한다.

```powershell
Set-Location practice/advanced-rag/instructor-starter-kit
Get-Location
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r ..\..\..\book\lessons\advanced-rag\requirements-labs.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest -q
npm.cmd ci
npm.cmd run build
```

기대 출력 예시:

```text
No broken requirements found.
342 passed
```

342는 기존 공개 배포 기준이다. 12/7 확인한 이미지 개편 병합 기준 SHA는 `df25c3278a5230c254898b04bc9f2ef9afac0a40`이다. 튜터가 최종 공지한 SHA에서 실제 테스트를 다시 실행하고 수치를 기록한다. 실패 0건과 빌드 성공을 확인한다. 새 창마다 UTF-8 초기화 세 줄을 실행한다. 가상환경 활성화가 필요하면 Starter Kit에서 .\.venv\Scripts\Activate.ps1을 실행한다. 실행 정책 오류가 나면 위의 Python 실행 파일 직접 호출 방식을 사용한다.

**완료 기준:** 개인 Fork, SHA, 로컬 테스트 및 빌드 결과 기록.

## STEP 02 — 강사 공동작업자 초대

현재 PowerShell에서 실행한다.

```powershell
$studentId = gh api user --jq .login
gh repo view "$studentId/ai-agent-practice" --web
```

브라우저에서 본인 계정의 Fork인지 확인한다. Settings → Collaborators 또는 Collaborators and teams → Add people → GilbertMoon 검색 → 초대 발송. 이미 초대되었으면 중복 초대하지 않는다. 강사가 수락하면 접근 확인을 요청한다. 일반 Collaborator인 강사가 학생 Fork Settings에 접근할 때 404가 나올 수 있다. 학생 본인의 Settings에서 진행한다.

**완료 기준:** 초대 발송 및 강사 수락/접근 확인. 수락 전에는 PENDING.

## STEP 03 — Supabase / Vercel 신청 DM 및 접근 확인

[Supabase](https://supabase.com/dashboard)와 [Vercel](https://vercel.com/dashboard)에 본인 계정으로 가입 또는 로그인한다. Slack에서 강사에게 아래 내용을 DM으로 보낸다. 공개 채널에 이메일을 올리지 않는다.

```text
[Advanced RAG 실습 환경 사용 신청]
이름:
GitHub ID:
GitHub Repository URL:
Vercel Username:
Vercel 가입 이메일:
Supabase 가입 이메일:
신청 서비스: 모두
강사 Collaborator 초대: 완료 / 대기
시작 SHA:
```

강사가 지정한 프로젝트 이름과 접근 권한을 회신할 때까지 기다린다. 초대 메일을 수락하고 각 대시보드에서 지정 프로젝트만 확인한다. 임의로 유료 플랜을 신청하거나 다른 학생 프로젝트를 열지 않는다. 프로젝트가 보이는 것만으로 격리가 검증된 것은 아니다. 강사에게 학생별 프로젝트 권한과 키 접근 범위 확인을 요청한다. 다른 학생의 키 또는 공유 service_role 키를 사용하지 않는다.

**완료 기준:** DM 발송, 지정 Supabase/Vercel 프로젝트 접근 확인, CRUD 쓰기 승인. 미승인 시 STEP 04 HOLD.

## STEP 04 — 기본 CRUD, pgvector 및 Vercel 연결 확인

현재 공개 Starter Kit에는 독립적인 학생용 CRUD 웹 API가 없다. /api/query는 질의응답 API이고 poc_chunks는 RAG 데이터 테이블이다. 이 테이블을 CRUD 테스트 대상으로 사용하지 않는다. 아래 SQL은 별도의 임시 테이블을 사용한 교육용 DB CRUD 검증이다. Vercel은 별도로 배포된 MOCK 서비스의 health를 확인한다. 두 결과는 Vercel→Supabase 통합 CRUD 검증을 의미하지 않는다.

### 04-1. Supabase SQL Editor CRUD

강사가 지정한 본인 프로젝트 및 쓰기 승인을 확인한다. SQL Editor → New query에서 아래 첫 블록은 설명용으로 읽고, 실제 검증은 두 번째 블록만 실행한다. 임시 테이블은 세션 전용이다. 운영 테이블, RLS, 권한은 변경하지 않는다.

```sql
begin;
create temporary table chapter00_crud_test (
  id integer primary key,
  note text not null
) on commit drop;
insert into chapter00_crud_test values (1, 'created');
select 'CREATE' as step, count(*) = 1 as passed
from chapter00_crud_test where id = 1;
select 'READ' as step, note = 'created' as passed
from chapter00_crud_test where id = 1;
update chapter00_crud_test set note = 'updated' where id = 1;
select 'UPDATE' as step, note = 'updated' as passed
from chapter00_crud_test where id = 1;
delete from chapter00_crud_test where id = 1;
select 'DELETE' as step, count(*) = 0 as passed
from chapter00_crud_test where id = 1;
rollback;
```

SQL Editor가 마지막 결과만 표시할 수 있으므로 다음 검증 블록을 사용한다. 첫 블록은 설명용이며 중복 실행할 필요 없다. 각 단계의 결과를 임시 표에 모아 모두 true인지 검증한다. 두 임시 테이블은 ON COMMIT DROP으로 제거되고 검증 실패 시 예외가 발생한다. 영구 테이블 변경은 없다.

```sql
begin;
create temporary table chapter00_crud_test (
  id integer primary key, note text not null
) on commit drop;
create temporary table chapter00_results (
  step text, passed boolean
) on commit drop;
insert into chapter00_crud_test values (1, 'created');
insert into chapter00_results
select 'CREATE', count(*) = 1 from chapter00_crud_test where id = 1;
insert into chapter00_results
select 'READ', count(*) = 1 from chapter00_crud_test
where id = 1 and note = 'created';
update chapter00_crud_test set note = 'updated' where id = 1;
insert into chapter00_results
select 'UPDATE', count(*) = 1 from chapter00_crud_test
where id = 1 and note = 'updated';
delete from chapter00_crud_test where id = 1;
insert into chapter00_results
select 'DELETE', count(*) = 0 from chapter00_crud_test where id = 1;
do $$
declare failed integer;
begin
  select count(*) into failed from chapter00_results where not passed;
  if failed <> 0 or (select count(*) from chapter00_results) <> 4 then
    raise exception 'CRUD validation failed';
  end if;
end $$;
commit;
select 'CRUD' as check_name, 'CREATE/READ/UPDATE/DELETE assertions passed' as result;
```

기대: 마지막 SELECT의 assertions passed와 SQL 오류 없음. 네 단계 모두 true일 때만 검증을 통과한다. 오류가 있거나 결과를 확인하지 못하면 성공으로 추정하지 않는다. 오류 시 rollback;을 실행하고 중단한다. SQL Editor 권한으로 실행한 테스트는 일반 사용자 RLS 또는 API 권한 검증이 아니다.

### 04-2. pgvector 활성화 및 확인

승인된 본인 Supabase 프로젝트에서 Database → Extensions → vector를 확인한다. 없으면 튜터가 활성화하거나 명시적 승인 후 SQL Editor에서 아래 명령을 실행한다. 기존 확장의 스키마를 변경하지 않는다.

```sql
create extension if not exists vector with schema extensions;
```

별도 실행:

```sql
select current_database() as database_name, current_user as db_user,
       (select extversion from pg_extension where extname = 'vector') as vector_version,
       to_regclass('public.poc_chunks') as rag_table;
```

vector_version이 NULL이 아니면 통과이다. rag_table은 아직 NULL일 수 있다. 권한 오류는 HOLD이며 다른 프로젝트에서 실행하지 않는다.

### 04-3. Vercel Git 연결 및 MOCK health

강사가 관리하는 학생별 승인 프로젝트를 사용한다. 학생은 본인 GitHub 계정에서 Vercel GitHub App의 해당 Fork 접근을 허용하고, 강사는 승인 프로젝트의 Settings → Git 연결 또는 New Project → Import Git Repository에서 해당 Fork를 연결한다. 개인 Hobby로 임의 전환하거나 유료 플랜을 추가하지 않는다. 연결 권한이 부족하면 HOLD 후 튜터가 해결한다.

- Root Directory: practice/advanced-rag/instructor-starter-kit
- Framework: Vite
- Build Command: npm run build
- Output Directory: dist
- Preview 환경 LIVE_ENABLED=0, 비밀키 추가 금지

기존 운영 배포를 변경하지 않는다. 승인된 사전 준비 브랜치로 Preview를 생성하고 Deployments에서 Ready 및 커밋 SHA를 확인한다. 로그인된 브라우저에서 Preview UI와 /api/health를 확인한다. CLI는 보호되지 않은 승인 환경에서만 보조로 실행한다.

```powershell
$url = (Read-Host '강사가 승인한 MOCK Preview URL').TrimEnd('/')
Invoke-RestMethod "$url/api/health" | Format-List
```

기대: status=ok, MOCK 질문은 근거 부족 보류. 보호된 배포가 401/403이면 승인된 로그인 브라우저에서 확인하고 보호를 해제하지 않는다. health는 DB 연결 증거가 아니다. 실제 모델 호출, 임베딩, 운영 DB 변경은 하지 않는다.

**완료 기준:** CRUD 4개 실제 결과, vector_version, Vercel Git 연결·Preview Ready·커밋 SHA·health 결과 기록. 통합 웹 CRUD가 필수라면 강사가 승인한 별도 테스트 API가 제공될 때까지 HOLD.

## STEP 05 — 실제 RAG 및 LangSmith 사전 준비

[터미널 B · Starter Kit] 기존 .env는 덮어쓰지 않는다. Git 제외 여부가 확인되지 않으면 키를 입력하지 않는다.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
git check-ignore .env
git ls-files -- .env
```

기대: 첫 Git 명령은 .env를 표시하고 마지막 명령은 아무것도 표시하지 않는다. 이미 추적된 비밀 파일은 강사와 처리하고 키를 교체한다.

강사가 지정한 개인별 OpenAI 프로젝트 키 및 실제 채팅 모델, 본인 Supabase URL과 서버 전용 service_role 키를 로컬 .env에 설정한다. POC_TOKEN은 학생별 임의 토큰을 사용한다. 임베딩 모델은 코드에 고정된 text-embedding-3-small(1536차원)이다. 공유 키, 비밀값의 화면 출력·커밋·공개 배포는 금지한다. LIVE_ENABLED=0을 유지하며 이 단계에서 모델이나 임베딩을 호출하지 않는다. 강사와 학생별 총 비용 한도 및 LIVE 요청 상한을 확인한다(프로세스 상한은 총 비용 한도가 아니다).

[LangSmith](https://smith.langchain.com/)에 로그인해 개인 교육 프로젝트를 만들고 개인 API 키를 로컬 .env에 설정한다. LANGSMITH_PROJECT는 실제 프로젝트명, LANGSMITH_TRACING=false로 시작한다. Chapter 01에서 허용된 교육 자료 범위 안에서만 자동 추적을 켠다. Trace에 질문·검색 문서 내용이 포함될 수 있다. 미확인 범위는 추적하지 않는다.

아래 검사는 키 값이 아니라 설정 여부만 출력하고 네트워크를 사용하지 않는다.

```powershell
.\.venv\Scripts\python.exe -c "from dotenv import dotenv_values; d=dotenv_values('.env'); keys=('OPENAI_API_KEY','CHAT_MODEL','SUPABASE_URL','SUPABASE_SERVICE_ROLE_KEY','POC_TOKEN','LANGSMITH_API_KEY','LANGSMITH_PROJECT'); print('\n'.join(k+': '+('SET' if (d.get(k) or '').strip() else 'MISSING') for k in keys)); print('LIVE_ENABLED='+('OFF' if d.get('LIVE_ENABLED')=='0' else 'CHECK')); print('LANGSMITH_TRACING='+('OFF' if d.get('LANGSMITH_TRACING','false').lower()=='false' else 'CHECK'))"
```

키 존재 검사만으로 연결 성공을 의미하지 않는다. 강사가 지정한 학생 프로젝트에서 RAG용 schema.sql의 적용 여부를 SQL Editor로 확인한다. 신규 격리 프로젝트에만 강사 확인 후 Starter Kit의 supabase/schema.sql 전체를 적용한다. 기존 데이터·마이그레이션이 있으면 임의 재적용하지 않는다.

```sql
select to_regclass('public.poc_chunks') as rag_table,
       (select format_type(a.atttypid,a.atttypmod)
        from pg_attribute a where a.attrelid=to_regclass('public.poc_chunks')
        and a.attname='embedding' and not a.attisdropped) as embedding_type,
       exists(select 1 from pg_proc p join pg_namespace n on n.oid=p.pronamespace
              where n.nspname='public' and p.proname='poc_match_chunks') as rpc_present;
```

기대: poc_chunks, vector(1536) 또는 스키마가 붙은 동등한 타입, rpc_present=true. 이는 존재 검사이며 실제 RPC/권한/모델 연결은 Chapter 01에서 검증한다.

공통 자료는 [문서·평가셋 준비 안내](../chapter01/corpus_readiness.md)를 따른다. 강사가 제공한 문서와 개발셋만 사용한다. 최종 평가 정답은 공개 저장소에 넣지 않는다. 미제공 자료는 준비 완료로 기록하지 않는다.

## 완료 기록 제출

[checklist.md](checklist.md)를 복사하여 작성하고 강사에게 DM으로 제출한다. 비밀키, 토큰, 비밀번호, 타 학생 데이터는 제출하지 않는다. 모든 필수 항목을 강사가 확인하면 Chapter 01을 시작한다.
