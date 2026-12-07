# Lesson 19 검증 기록 — 학생용 v0.6
기존 원문은 이미지 계획만 포함. Chapter 03은 고정 어휘 벡터 및 고정 규칙 답변. 기존 PoC는 단일 RPC top4, 버전 필터 및 Hybrid 미구현. 이 장은 별도 실습으로 검색 순위 비교를 제공한다.
| 검증 | 증거 | 상태 |
|---|---|---|
| 환경/상대 경로 | Python·잠금 패키지·Chapter 01/03 SHA | NOT_RUN |
| 16 STEP | 기대/실제·오류·복구·시간 | NOT_RUN |
| 자동 테스트 14개 | unittest 로그 | NOT_RUN |
| 비교 평가 | 동일 Q01~05, corpus, k, 5 profiles | NOT_RUN |
| 별도 진단 | paraphrase, negation, metadata filter, multiquery | NOT_RUN |
| 실제 DB/LLM/검색 모델 | 승인 및 실측 | HOLD |
| 기존 API/UI | pytest/health/MOCK | NOT_RUN |
| SVG/4시간 리허설 | 등록·렌더링·실측 | NOT_RUN |

기록: 실행 SHA, fixture 해시, 환경, Top-K, 모델/차원, 각 질문 후보·기대 ID·실제 ID·답변·보류, 지표 분모, 지연, 호출 수. MRR은 reciprocal_rank 평균. 외부 비용 0은 코드 경로에 한하며 실제 모델 비교가 아니다. 공통 질문 5개는 회귀용이며 독립 평가 아님. metadata filter는 별도 진단, 실제 보안 아님. baseline은 기존 Chapter 03의 제한도 그대로 유지한다. 비지원 표현 보류는 개선 경로에만 적용되므로 해당 진단을 공통 성능 비교에 혼합하지 않는다. 실제 운영 코드 변경 없음.

## 별도 진단 D01 (공통 평균에 합산 금지)
질문: 안전대 보유 수량, 기대 FALL-01 / 8개, k=1.
| 전략 | Top1 실제 | 답변 | 보류 | 판정 |
|---|---|---|---|---|
| baseline | | | | NOT_RUN |
| keyword | | | | NOT_RUN |
| hybrid | | | | NOT_RUN |
| rewrite | | | | NOT_RUN |
| improved | | | | NOT_RUN |

HEAD, Git blob ID, 작업 파일 SHA256, CRLF/LF 차이 기록. 고정 실행 순서 지연 편향 주의. 원본 JSON은 C:\temp에 보존.
