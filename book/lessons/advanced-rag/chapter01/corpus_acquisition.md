# Chapter 01 — 학생 직접 다운로드 가이드 (20종 / 609쪽)

교수자가 PDF 묶음을 배포할 필요 없이 각 학생이 공식 사이트에서 동일한 버전의 원본을 다운로드한다. 기존 조사 매니페스트의 링크와 해시를 사용하며 현재 모든 링크의 재다운로드 성공이 확인된 것은 아니다. 교육용 문서이며 현장 작업 승인이나 최신 법적 판단을 대체하지 않는다.

## 1. 저장 폴더 만들기

Starter Kit 가상환경을 활성화한 PowerShell에서 실행한다. Git 저장소 밖에 원본을 둔다.

```powershell
$corpus = 'C:\temp\advanced-rag-corpus'
New-Item -ItemType Directory -Path $corpus -Force
explorer.exe $corpus
```

## 2. 공식 출처에서 PDF 다운로드

아래 표의 PDF 링크를 클릭하고 다운로드된 파일을 지정된 이름으로 저장한다. PDF 링크가 실패하면 공식 게시물을 열어 해당 제목의 첨부파일을 선택한다. 기존 파일을 무조건 덮어쓰지 않는다.

| 저장 파일명 | 문서 제목 | 페이지 | 다운로드 | 공식 출처 |
|---|---|---:|---|---|
| D01.pdf | 비계 구조 및 안전작업에 관한 기술지원규정 D-C-7-2026 | 72 | [PDF](https://portal.kosha.or.kr/openapi/v1/file/down/CTC2026012914243912403149/3) | [공식 출처](https://portal.kosha.or.kr/archive/resources/tech-support/search/const/history?techGdlnNo=D-C-7-2026) |
| D02.pdf | 거푸집 및 동바리 안전작업에 관한 기술지원규정 D-C-9-2026 | 36 | [PDF](https://portal.kosha.or.kr/openapi/v1/file/down/CTC2026012914300744191890/2) | [공식 출처](https://portal.kosha.or.kr/archive/resources/tech-support/search/const/history?techGdlnNo=D-C-9-2026) |
| D03.pdf | 건설현장 위험 기계·장비 표준 작업계획서 개정판 | 129 | [PDF](https://moel.go.kr/local/busan/common/downloadFile.do?file_seq=20250301711&bbs_seq=20250300967&bbs_id=LOCAL1) | [공식 출처](https://moel.go.kr/local/busan/news/notice/noticeView.do?bbs_seq=20250300967) |
| D04.pdf | 건설공사 안전관리 매뉴얼 2024 | 122 | [PDF](https://www.molit.go.kr/LCMS/DWN.jsp?fold=/scmo0401/&fileName=%EA%B1%B4%EC%84%A4%EA%B3%B5%EC%82%AC+%EC%95%88%EC%A0%84%EA%B4%80%EB%A6%AC+%EB%A7%A4%EB%89%B4%EC%96%BC%282024%29.pdf) | [공식 출처](https://www.molit.go.kr/srocm/USR/BORD0201/m_13077/DTL.jsp?id=scmo0401&idx=16612&mode=view) |
| D05.pdf | 안전난간 및 지붕 위험방지 | 4 | [PDF](https://moel.go.kr/local/busan/common/downloadFile.do?file_seq=20250301712&bbs_seq=20250300967&bbs_id=LOCAL1) | [공식 출처](https://moel.go.kr/local/busan/news/notice/noticeView.do?bbs_seq=20250300967) |
| D06.pdf | 50억원 이상 시공현장 자율점검표 | 8 | [PDF](https://moel.go.kr/local/busan/common/downloadFile.do?file_seq=20250301709&bbs_seq=20250300967&bbs_id=LOCAL1) | [공식 출처](https://moel.go.kr/local/busan/news/notice/noticeView.do?bbs_seq=20250300967) |
| D07.pdf | 2026 장마철 건설현장 안전보건 길잡이 | 138 | [PDF](https://www.moel.go.kr/local/seoulseobu/common/downloadFile.do?file_seq=20260600252&bbs_seq=20260600131&bbs_id=LOCAL1) | [공식 출처](https://www.moel.go.kr/local/seoulseobu/news/notice/noticeView.do?bbs_seq=20260600131) |
| D08.pdf | 최근 건설현장 사망사고 사례 | 2 | [PDF](https://www.moel.go.kr/local/daejeon/common/downloadFile.do?file_seq=20220302712&bbs_seq=20220301668&bbs_id=LOCAL5) | [공식 출처](https://www.moel.go.kr/local/daejeon/info/dataroom/view.do?bbs_seq=20220301668) |
| D09.pdf | 2019년 상반기 중대재해 사고사례 1 | 17 | [PDF](https://www.moel.go.kr/local/seouldongbu/common/downloadFile.do?file_seq=20190701471&bbs_seq=20190700845&bbs_id=LOCAL5) | [공식 출처](https://www.moel.go.kr/local/seouldongbu/info/dataroom/view.do?bbs_seq=20190700845) |
| D10.pdf | 2019년 상반기 중대재해 사고사례 2 | 7 | [PDF](https://www.moel.go.kr/local/seouldongbu/common/downloadFile.do?file_seq=20190701472&bbs_seq=20190700845&bbs_id=LOCAL5) | [공식 출처](https://www.moel.go.kr/local/seouldongbu/info/dataroom/view.do?bbs_seq=20190700845) |
| D11.pdf | 2026 해빙기 건설현장 핵심안전수칙 | 2 | [PDF](https://www.moel.go.kr/common/downloadFile.do?file_seq=20260201643&bbs_seq=20260200944&bbs_id=29&file_ext=pdf) | [공식 출처](https://www.moel.go.kr/policy/policydata/view.do?bbs_seq=20260200944) |
| D12.pdf | 비계 안전조치 | 4 | [PDF](https://www.moel.go.kr/local/daegu/common/downloadFile.do?file_seq=20261000924&bbs_seq=20261000585&bbs_id=LOCAL5) | [공식 출처](https://www.moel.go.kr/local/daegu/info/dataroom/view.do?bbs_seq=20261000585) |
| D13.pdf | 추락에 의한 위험방지 | 6 | [PDF](https://moel.go.kr/local/busan/common/downloadFile.do?file_seq=20250301713&bbs_seq=20250300967&bbs_id=LOCAL1) | [공식 출처](https://moel.go.kr/local/busan/news/notice/noticeView.do?bbs_seq=20250300967) |
| D14.pdf | 20대 건설사 안전보건 우수사례 안내서 | 24 | [PDF](https://www.moel.go.kr/local/uijeongbu/common/downloadFile.do?file_seq=20260301174&bbs_seq=20260300606&bbs_id=LOCAL1) | [공식 출처](https://www.moel.go.kr/local/uijeongbu/news/notice/noticeView.do?bbs_seq=20260300606) |
| D15.pdf | 건설현장 추락사고 예방 자율점검표 | 2 | [PDF](https://moel.go.kr/local/busan/common/downloadFile.do?file_seq=20250301710&bbs_seq=20250300967&bbs_id=LOCAL1) | [공식 출처](https://moel.go.kr/local/busan/news/notice/noticeView.do?bbs_seq=20250300967) |
| D16.pdf | 굴착공사장 안전관리 강화방안 | 27 | [PDF](https://www.molit.go.kr/portal/common/download/DownloadMltm2.jsp?FileName=250528%28%EC%A1%B0%EA%B0%84%29%28%EB%B3%84%EC%B2%A8%29+%EA%B5%B4%EC%B0%A9%EA%B3%B5%EC%82%AC%EC%9E%A5+%EC%95%88%EC%A0%84%EA%B4%80%EB%A6%AC+%EA%B0%95%ED%99%94%EB%B0%A9%EC%95%88%28%EA%B1%B4%EC%84%A4%EC%95%88%EC%A0%84%EA%B3%BC%29.pdf&FilePath=%2Fupload%2Fportal%2FDextUpload%2F202505%2F20250527_093729_360.pdf) | [공식 출처](https://www.molit.go.kr/portal/common/download/DownloadMltm2.jsp?FileName=250528%28%EC%A1%B0%EA%B0%84%29%28%EB%B3%84%EC%B2%A8%29+%EA%B5%B4%EC%B0%A9%EA%B3%B5%EC%82%AC%EC%9E%A5+%EC%95%88%EC%A0%84%EA%B4%80%EB%A6%AC+%EA%B0%95%ED%99%94%EB%B0%A9%EC%95%88%28%EA%B1%B4%EC%84%A4%EC%95%88%EC%A0%84%EA%B3%BC%29.pdf&FilePath=%2Fupload%2Fportal%2FDextUpload%2F202505%2F20250527_093729_360.pdf) |
| D17.pdf | 데크플레이트 사고예방 | 2 | [PDF](https://www.moel.go.kr/local/daegu/common/downloadFile.do?file_seq=20261000922&bbs_seq=20261000585&bbs_id=LOCAL5) | [공식 출처](https://www.moel.go.kr/local/daegu/info/dataroom/view.do?bbs_seq=20261000585) |
| D18.pdf | 올바른 안전대 사용을 위한 ABC OPS | 3 | 게시물에서 웹용 선택 | [공식 출처](https://portal.kosha.or.kr/archive/cent-archive/master-arch/master-list1/master-detail1?medSeq=43396) |
| D19.pdf | 굴착공사 핵심 안전수칙 및 점검사항 | 2 | [PDF](https://www.moel.go.kr/local/seosan/common/downloadFile.do?file_seq=20260301410&bbs_seq=20260300760&bbs_id=LOCAL5) | [공식 출처](https://www.moel.go.kr/local/seosan/info/dataroom/view.do?bbs_seq=20260300760) |
| D20.pdf | 2026 장마철 건설현장 핵심안전수칙 | 2 | [PDF](https://www.moel.go.kr/local/seoulseobu/common/downloadFile.do?file_seq=20260600253&bbs_seq=20260600131&bbs_id=LOCAL1) | [공식 출처](https://www.moel.go.kr/local/seoulseobu/news/notice/noticeView.do?bbs_seq=20260600131) |

D18은 웹용 PDF만 공통 코퍼스에 넣는다. STEP 04의 웹용 파일을 이미 받은 학생은 동일 파일을 D18.pdf로 복사하면 된다. 인쇄용은 파서 비교용이며 중복 적재하지 않는다. 20종은 이후 과정에서 계속 사용하는 공통 자료이며 첫 실습은 D18부터 시작한다.

## 3. 다운로드 결과 검증

Starter Kit 폴더에서 활성 가상환경을 유지한 채 다음 명령을 실행한다. 기존 Fork에 검증기와 매니페스트가 없다면 최신 공개 원본의 두 파일을 내려받아 같은 chapter01 폴더에 둔다.

```powershell
Push-Location ..\..\..\book\lessons\advanced-rag\chapter01
$report = Join-Path $corpus ('verify-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.json')
python verify_corpus.py $corpus --report $report
$verifyExit = $LASTEXITCODE
Get-Content -LiteralPath $report -Raw -Encoding UTF8 | ConvertFrom-Json | Select-Object -ExpandProperty results | Format-Table document_id,status
Pop-Location
```

전체 확보 시 기대값은 PASS 20/20이다. MISSING은 누락, MISMATCH는 해시·크기·페이지 불일치, ERROR는 읽기 오류다. 부분 검증은 부분 결과로 기록하고 파일을 다시 확인한다. 해시를 임의 변경하거나 다른 문서로 대체하지 않는다. 이 검사는 API 호출·DB 쓰기를 하지 않는다.

## 4. Chapter 01 실제 적재와 연결

STEP 04~06의 파서 비교는 기존 파일명과 경로를 유지한다. 9-B에서 D18을 먼저 적재하며, 해당 파일의 검증 PASS와 학생별 외부 전송·비용·DB 쓰기 승인을 확인한 경우만 수행한다. 기존 적재 기록에서 동일 문서가 이미 적재되었으면 재적재하지 않는다. Starter Kit 폴더에서 실행한다.

```powershell
$pdf = Join-Path $corpus 'D18.pdf'
python scripts/ingest.py $pdf --dry-run --parser auto
```

Dry-run 결과를 확인한 뒤 9-B의 승인된 실제 적재 명령과 LIVE 검증 절차를 따른다. 나머지 문서는 학생별 승인 한도와 수업 진행에 맞춰 같은 방식으로 추가한다. 20개 일괄 유료 적재는 하지 않는다. 기존 데이터의 source 파일명과 매니페스트 ID를 대응시켜 평가 기록에 남긴다.

## 5. 제출 기록

다운로드 검증 결과(문서 ID와 PASS/MISSING/MISMATCH/ERROR), 실제 적재 범위, 미확보 사유를 기록한다. PDF 원본·비밀키·민감한 Trace는 공개 Git에 넣지 않는다. 개발 평가셋 30문항과 최종 평가셋 20문항은 별도 검수 대상이며 이 다운로드 가이드가 정답을 제공하는 것은 아니다.
