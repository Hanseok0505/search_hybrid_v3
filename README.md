# Construction Hybrid AI Search Platform (v8qg + LangGraph)

> v8 기반(구조/컴포넌트 유지) + Redis Outbox(스케일) + Neo4j KG(증강 검색) + **LangChain/LangGraph 기반 Query Planner + LLM rerank/답변 품질 강화** 버전입니다.

건설 프로젝트 문서를 대상으로 **Tika + Upstage DP** 기반 추출, **ES(BM25) + Milvus(ANN) 하이브리드 검색**, **Neo4j 그래프**, 그리고 **LLM 기반 소프트 링크(후보) → 승인/자동승격 → 하드 링크(확정)**까지 포함한 운영형 코드베이스입니다.
- **Graph-Augmented Retrieval(GAR)**: 검색 1차 결과/코드 기반으로 Neo4j에서 **공유 엔티티 1-hop 확장** → 문서풀을 소폭 확장해 고도 질문(영향/연관/추적)에 대응 (Redis 캐시/하드 리밋)

## 핵심 기능
- **Ingest**: FTP/NAS → (ZIP 안전해제/중첩제한/암호화차단/폭탄탐지) → 파일유형 라우팅 → Tika 우선 추출 → 품질 낮으면 Upstage DP(마크다운) 보완
- **분류**: 보안등급/체계분류(룰 기반) + signals/refs(도면/CO/NCR/RFI/규격/지연일 등) 추출
- **저장**: security_level 기반 버킷 분기 저장(로컬 MVP, 운영에서는 S3 호환으로 교체)
- **Index**: ES doc_index + chunk_index + entity_index / Milvus chunks + entity_cards / Neo4j 관계
- **Search API**: `/search` (하이브리드) + `/chat` (근거 [C#] 기반 답변)
- **LLM Planner (LangChain/LangGraph)**: 의도분석/라우팅 + 질문강화(Rewrite) + 쿼리확장(Expansion) → 검색/답변 품질 향상 (Redis 캐시)
- **Soft Link**: LLM이 후보 엔티티 풀(Neo4j+ES+Milvus) 내에서만 링크 후보 추천 → `SUGGESTS_LINK(proposed)`
- **Admin 승인**: `/admin/softlinks/*` 승인 시 `RELATES_TO` 하드링크 승격 + WORM audit 기록
- **자동승격(옵션)**: 엄격 조건(conf>=0.92 & evidence에 ID 포함 등)만 자동 approve
- **UI 지원**: 문서별 후보 링크/승인 링크 조회 + evidence offset(start/end) 제공(하이라이트 가능)
- **Review Dashboard**: `/ui/review_dashboard.html` (리뷰 처리량/리드타임/SLA/리뷰어 리더보드) + `/admin/softlinks/metrics` API



## 스케일링 포인트 (v8 기반 고도화)
- **Outbox Queue (Redis Streams)**: 문서 이벤트를 Redis Streams로 큐잉하고, 워커는 Consumer Group으로 수평 확장합니다.  
  이벤트에는 **payload_uri(오브젝트 스토리지 URI)** 만 넣어 큐/메모리를 가볍게 유지합니다.  
  실패 시 재시도(`OUTBOX_MAX_ATTEMPTS`) 후 `outbox_dead`로 **Dead-letter** 라우팅합니다.
- **Chunk 인덱싱 Bulk 처리**: ES chunk_index는 per-chunk 단건 호출 대신 bulk로 적재하여 처리량을 크게 개선합니다.
- **검색 페이징/다양성**: `/search`에서 `page/page_size/max_chunks_per_doc`를 지원하여 결과를 페이지 단위로 제공하고, 문서 1개에 쏠림을 완화합니다.
- **ES-only Degraded 모드**: Milvus/Embedding이 일시적으로 실패하면 ES(BM25) 결과만으로도 검색이 동작하도록 degrade 합니다.
- **Rule + LLM Query Planning**: 룰 기반 확장(`config/query_expansion.yaml`)은 항상 가볍게 적용 가능하고, 고도 질문은 LLM Planner가 **질문강화/쿼리확장/라우팅**을 추가합니다.
  - 캐시: `CACHE_TTL_PLAN`로 Planner 결과를 Redis에 캐시(대량 트래픽에서 비용/지연 완화)
  - 토글: `AGENT_ENABLED`, `AGENT_USE_LANGGRAPH`, `PLANNER_MODE=auto|always|off`

## 정책 파일
- 추출 정책: `config/extraction_policy.yaml` (Tika 우선, DP fallback, AB-test/choose-best 옵션)
- 하드링크 규칙: `config/link_rules.yaml`
- 소프트링크 승격 정책: `config/softlink_policy.yaml`
- (신규) **프로젝트별 오버라이드**: `config/projects/{PROJECT_ID}/...` 에 동일 파일명을 두면 해당 프로젝트에만 적용
  - 예: `config/projects/PJT-2025-001/softlink_policy.yaml`


## 빠른 시작(로컬)
1) 환경 파일 준비
```bash
cp .env.example .env
```

2) (선택) docker-compose로 의존 서비스 실행
```bash
docker compose up -d
```

3) 인덱스/컬렉션/제약 생성
```bash
python scripts/run_00_setup_all.py
```

4) 샘플 데이터 인덱싱
```bash
python scripts/run_01_load_and_index_all.py
```

5) API 실행
```bash
python scripts/run_20_api.py
```

## 소프트링크 운영 흐름
- worker가 문서 upsert 후 소프트링크 후보 생성(LLM)
- 관리자가 `/admin/softlinks/list`로 검토 후 approve → 하드링크 승격(RELATES_TO)
- `scripts/run_60_expire_softlinks.py`로 오래된 후보 만료 처리

## 주의/권장
- 운영에서는 **ACL/보안등급 정책**을 실제 IdP/JWT/정책엔진과 결합 권장
- Upstage DP는 비용/지연이 있으므로 **Tika 우선 → DP fallback** 전략을 기본으로 구성
- zip safety는 반드시 audit에 남겨 조사 가능하게 운용 권장

## Admin UI (Softlink 승인 콘솔)
API 실행 후 아래 경로에서 간단 UI를 사용할 수 있습니다.

- `http://localhost:8080/ui/admin_softlinks.html`

토큰(JWT)이 없으면 `JWT_REQUIRED=false`인 환경에서만 동작하며, 운영에서는 admin/pm 역할 토큰을 권장합니다.

## S3 호환 Object Storage 연동
`.env`에서 아래를 설정하면 원본/추출물 저장이 S3(또는 SCP Object Storage, MinIO 등)로 전환됩니다.

- `OS_BACKEND=s3`
- `S3_ENDPOINT_URL=...`
- `S3_ACCESS_KEY=...`
- `S3_SECRET_KEY=...`
- (옵션) `S3_SSE=aws:kms`, `S3_KMS_KEY_ID=...`



## 추출 품질 정책(Tika → DP Fallback)
- 기본은 **Apache Tika 우선**이며, `config/extraction_policy.yaml`의 품질 점수/문자수/노이즈 비율 기준에 따라 **Upstage DP로 자동 fallback**합니다.
- 운영에서는 `EXTRACTION_POLICY_PATH`로 정책 파일을 교체할 수 있습니다.
- Upstage API Key가 없으면 DP는 자동으로 비활성화되고(Tika only) 파이프라인은 계속 동작합니다.

## Rerank(선택)
- `RERANK_ENABLED=true`로 설정하면 하이브리드 결과 상위 후보를 **추가 재정렬**합니다.
- 기본 `RERANK_MODE=heuristic` (코드/섹션/refs 기반 가중치)
- 필요 시 `RERANK_MODE=llm`으로 OpenAI 호환 게이트웨이 기반 rerank도 사용할 수 있습니다(비용/지연 고려).

## Agent 기반 /chat (권장)
- 기본값(`AGENT_ENABLED=true`)에서는 `/chat`이 LangGraph 파이프라인으로 동작합니다.
  1) Planner: intent/라우팅 + 질문강화 + 쿼리확장
  2) Retrieval: ES+Milvus + (필요 시) Neo4j 그래프 확장
  3) Rerank: TopN 후보 재정렬(게이트/캐시)
  4) Answer: [C#] 근거 기반 답변 + (옵션) `ANSWER_REFINE_ENABLED=true`면 2-pass 편집

## v5 Improvements
- 문서 유형별 Softlink 프롬프트(주간/회의록/RFI/NCR/CO 등) + 후보(label,key) 검증 강화
- evidence_span이 본문에 없을 때 key 기반 evidence 자동 보정(오프셋 안정)
- Admin UI: preview+audit 이력 통합 표시, filter, approve+next/reject+next
- LLM rerank 비용 제어(요약/원인/대책 등 설명형 쿼리에만 topN 재정렬)


## v6 Improvements
- Softlink 후보 추천: evidence_spans(1~3) 다중 증거 + 오프셋 기반 게이팅(증거 없으면 drop)
- Admin 승인: bulk approve/reject/expire (`/admin/softlinks/decide_bulk`) + reviewer comment 저장/감사로그 기록
- Doc Viewer UI: 문서 본문 전체 보기 + softlink evidence offset 하이라이트 점프 (`/ui/doc_viewer.html`)
- API 안정성: /search, /chat의 sec_levels 처리 버그 수정


## v7 Improvements
- Softlink 검수 작업 큐: `assigned_to/assigned_at` 속성 + assignee 필터링 + "Claim next"(선점) 지원
  - API: `/admin/softlinks/assign`, `/admin/softlinks/claim_next`
  - UI: Admin Console 상단 필터(assignee/unassigned/SLA) + row release/assign
- Review SLA: `due_at` 자동 계산 + 상태(on_time/due_soon/overdue) 업데이트 + (옵션) 자동 만료
  - 정책: `config/softlink_policy.yaml` → `sla` 섹션
  - API: `/admin/softlinks/sla_tick`, Script: `scripts/run_62_sla_tick.py`
- 승인 시 엔티티 카드 자동 갱신: ES `entity_index` + Milvus `entity_cards_embedding` + Neo4j entity 노드(approval_count)
  - manual approve/bulk approve/auto approve 모두 적용(best-effort)
- Doc Viewer: evidence_spans(2~3) 각각 클릭 시 해당 위치로 점프/하이라이트(오프셋 없으면 preview fallback)

### 추가 UI
- Softlink Admin: `http://localhost:8080/ui/admin_softlinks.html`
- Document Viewer: `http://localhost:8080/ui/doc_viewer.html`


## 운영 유틸리티(가볍게 품질/보안 튜닝)

### 1) Term Catalog 제안 자동 생성 (no LLM)
검색 로그(Redis Streams)에 쌓인 **마스킹된 질의**를 기반으로, 부서/현장/공종의 **약어/표기 후보**를 자동 제안합니다.

```bash
python scripts/run_98_term_catalog_report.py --max-items 5000 --min-count 3 --topk 12
```

출력:
- `reports/term_catalog_suggestions.md`
- `reports/term_catalog_suggestions.yaml`

운영자는 보고서를 보고 `config/term_catalog.yaml`의 `synonyms`를 보강하면 됩니다.

### 2) Deny(차단) ACL 관리
문서 ACL(`acl: keyword[]`)에 deny term을 추가/삭제하여 특정 사용자/부서/역할을 즉시 차단할 수 있습니다.

CLI:
```bash
# 목록
python scripts/run_82_manage_deny.py list --doc-id DOC-001

# 추가 (base term 또는 deny:term 모두 허용)
python scripts/run_82_manage_deny.py add --doc-id DOC-001 --term user:U123 --term dept:SAFETY

# 제거
python scripts/run_82_manage_deny.py remove --doc-id DOC-001 --term deny:user:U123
```

API:
- `POST /admin/acl/deny/list`
- `POST /admin/acl/deny/add`
- `POST /admin/acl/deny/remove`

※ ES doc_index + chunk_index를 함께 업데이트하고, 옵션으로 Neo4j Document 노드의 `acl`도 갱신합니다.

### 3) Intent 기반 ABAC 부스트 튜닝
질문 의도(intent)에 따라 ABAC(부서/현장/공종) 컨텍스트 부스트를 조절합니다.

- 설정 파일: `config/intent_boost.yaml`
- env: `INTENT_BOOST_CONFIG=config/intent_boost.yaml`

예:
- `CODE_LOOKUP`: 코드/refs 중심 → ABAC 부스트 낮게
- `EXPLAIN_SUMMARY`/`RELATION_IMPACT`: 컨텍스트 중심 → ABAC 부스트 높게