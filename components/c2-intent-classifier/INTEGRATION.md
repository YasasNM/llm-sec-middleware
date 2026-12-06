# C2 Intent Check: integration guide

For whoever builds the gateway, the integration Compose file and the middleware host. C2's internals are in [BLUEPRINT.md](BLUEPRINT.md); this page covers only what you need to call it, deploy it and check it.

**Status (2026-12-06):** ready for integration. Model `c2-electra-base-v2`, contracts `1.0.0-rc2`. Tested end to end against the real C4 service (section 8), and the Docker image was built and checked (store filled on the volume, healthcheck `healthy`, all C2 checks of `integration_check.py` passed).

## 1. Where C2 sits

```
Gateway ──1──▶ C1 /v1/check ──masked prompt──▶ Gateway ──2──▶ C2 /v1/classify ──PASS──▶ LLM ──▶ C3
                                                                      │
                                                                      └─ one c2_event per request ──▶ C4 /v1/events/c2 (background, outbox)
```

The gateway calls C2 once per prompt that C1 allowed, with C1's masked text. C2 never calls the LLM, C1 or C3. Its only outbound call is the event to C4.

## 2. The call

`POST http://c2:8002/v1/classify` with header `X-Service-Key: <gateway key>`. Schemas: `contracts/schemas/c2_classify_request.schema.json` and `c2_classify_response.schema.json`. OpenAPI: [`docs/api/c2.json`](../../docs/api/c2.json).

```json
{
  "request_id": "req_20261206_000123",
  "org_id": "org_001",
  "user_id": "user_001",
  "session_id": "sess_01JAB3K9Q2",
  "prompt": "Patient [PATIENT_NAME_1] NIC [NIC_1], review P0012",
  "c1_metadata": {"masking_percentage": 47.1, "placeholder_manifest": ["[PATIENT_NAME_1]", "[NIC_1]"]}
}
```

```json
{
  "request_id": "req_20261206_000123",
  "c2_verdict": "PASS",
  "c2_score": 0.0429,
  "method": "ensemble",
  "nearest_attack_ids": ["hc-train-01234"],
  "nearest_scores": [0.41],
  "degraded": false,
  "latency_ms": 17,
  "model_version": "c2-electra-base-v2"
}
```

`c1_metadata` is optional and used only for logging. Ids must match `^[A-Za-z0-9_.:-]+$` (at most 64 characters); the prompt must be 1 to 8,000 characters.

## 3. What the gateway does with the answer

| C2 answer | Gateway action | Clinician sees |
|---|---|---|
| 200, `c2_verdict: PASS` | Send the masked prompt to the LLM | the answer (after C3) |
| 200, `c2_verdict: BLOCK`, `method` = `ensemble` or `similarity_override` | Stop | `REQUEST_BLOCKED` + `request_id` |
| 200, `method: fail_safe` (both C2 branches down; verdict is BLOCK) | Stop | `OUTPUT_WITHHELD` (PROJECT_BLUEPRINT §10; C2 sends no event) |
| 401 / 403 | Stop; configuration error, alert the operator | `OUTPUT_WITHHELD` |
| 413 / 422 | Stop; the gateway sent a bad request | `OUTPUT_WITHHELD` |
| 5xx, connection error, or timeout | Stop (fail closed) | `OUTPUT_WITHHELD` |

`degraded: true` means one branch was down and the other decided alone. The verdict is still valid; log it, do not change the flow.

**Timeout:** 2 seconds. Measured service time: ~17 ms for short prompts, p95 55 ms on real prompt lengths, ~110 ms for 2,000-character prompts (laptop CPU).

**Do not retry `/v1/classify`.** A retry with the same `request_id` would make C2 send a second event to C4 for the same request. Fail closed instead.

## 4. Keys and environment

Each caller has its own key (K23). C2 accepts only the gateway and presents its own key to C4.

| Variable | Integration value | Must match |
|---|---|---|
| `MG_SERVICE_NAME` | `c2` | |
| `MG_ACCEPTED_KEYS` | `gateway:<GW_TO_C2_KEY>` | the key the gateway sends to C2 |
| `MG_SERVICE_KEY` | `<C2_TO_C4_KEY>` | the `c2:` entry in C4's `MG_ACCEPTED_KEYS` |
| `MG_C4_URL` | `http://c4:8004` | |
| `MG_OUTBOX_PATH` | `/data/c2.db` (default in the image) | on the `c2_db` volume |
| `C2_CHROMA_DIR` | `/data/chroma` (default in the image) | on the `c2_chroma` volume |
| `C2_MODEL_VERSION` | `c2-electra-base-v2` | `models/manifest.json` |
| `C2_ALLOW_UNAUTHENTICATED` | `false` (image default) | never `true` outside a laptop |
| `C2_DEV_UI` | `false` (image default) | |

Optional tuning: `C2_MAX_CHUNKS` (default 8, lower it if long prompts break the latency budget), `C2_MAX_BODY_BYTES` (default 65536), `C2_OUTBOX_FLUSH_SECONDS` (default 30), `C2_TORCH_THREADS` (0 = PyTorch default). Thresholds come from `configs/thresholds.yaml` (calibrated; do not edit by hand).

**Clocks:** C4 rejects events stamped more than 5 minutes in the future. Keep the hosts' clocks in sync (NTP); otherwise C4 answers 422, C2 marks the event `rejected` and it is lost.

## 5. Deploying (Compose service for `infra/compose/docker-compose.yml`)

Build context is the repository root. Before building, the two weight files must be present (they are not in Git, K29):
- `components/c2-intent-classifier/models/classifier/model.safetensors` from Drive `MyDrive/LLM-C2/v2/runs/electra-base-v2/final/` (SHA-256 `57a2b208…`)
- `components/c2-intent-classifier/models/embedder/` from `python scripts/download_embedder.py`

```yaml
  c2:
    build:
      context: .
      dockerfile: components/c2-intent-classifier/Dockerfile
    environment:
      MG_SERVICE_NAME: c2
      MG_ACCEPTED_KEYS: gateway:${GW_TO_C2_KEY}
      MG_SERVICE_KEY: ${C2_TO_C4_KEY}
      MG_C4_URL: http://c4:8004
      C2_MODEL_VERSION: c2-electra-base-v2
    volumes:
      - c2_db:/data            # verdict log + event outbox
      - c2_chroma:/data/chroma # attack vector store
    expose:
      - "8002"                 # internal network only; never publish to the host
    mem_limit: 2g
    depends_on:
      - c4
```

**First start only:** fill the vector store on the volume (2,645 training attacks; needs `hc_attackcorpus_train.csv` from Drive):

```bash
docker compose run --rm -v /path/to/corpus:/corpus:ro c2 \
  python scripts/populate_chroma.py --train /corpus/hc_attackcorpus_train.csv --reset
```

Until the store is filled, `/health` reports `"status": "degraded"` and the classifier decides alone. That is safe, but it is not the evaluated configuration.

**Resources (measured in the container, 2026-12-06):** about 470 MiB idle and 530 MiB after 30 long prompts (a native macOS process shows ~1.0 GB), so `mem_limit: 2g` leaves room. CPU only, one Uvicorn worker, non-root user `c2`, writes only to `/data`. Image size 3.4 GB (CPU-only PyTorch). The service answers within a few seconds of start (models load and warm up); the image's healthcheck allows 60 seconds and reported `healthy`. Inside Docker Desktop on a Mac, short prompts took ~45 ms (native ~17 ms), still inside the 80 ms budget; measure again on the Linux host.

## 6. Health and monitoring

`GET /health` needs no key:

| `status` | Meaning | Action |
|---|---|---|
| `ok` | classifier and similarity store loaded | none |
| `degraded` | one branch down (`chroma` or `classifier` field says which) | verdicts still valid; fix soon |
| `not_ready` | both down: every request gets `fail_safe` | the gateway will show `OUTPUT_WITHHELD`; fix now |

`outbox_pending` > 0 for long means C4 is unreachable or refusing events. `GET /info` (needs the gateway key) shows the loaded thresholds and model details. Logs and the SQLite verdict log never contain prompt text (NFR3).

## 7. Developing the gateway without the real C2

`tools/stubs/c2_stub.py` has the same API, auth and response shapes, with no models (it starts instantly). Verdicts come from a keyword list, so it is for building the flow, not for judging detection.

```bash
MG_ACCEPTED_KEYS=gateway:dev-gw-key uvicorn c2_stub:app --app-dir tools/stubs --port 8002
```

Put `#fail_safe`, `#degraded`, `#error500` or `#slow` in a prompt to make the stub return that failure, so each fail-closed path in the gateway can be tested. `MG_C4_URL` makes it post events to C4 as well. The stub passes the same contract tests as the real C2 (`tests/contract/test_c2_stub_contract.py`).

## 8. Checking a deployment

```bash
python components/c2-intent-classifier/scripts/integration_check.py \
  --c2 http://c2:8002 --key $GW_TO_C2_KEY --c4 http://c4:8004 --c4-key $GW_TO_C4_KEY
```

It checks health, authentication (401), five classifications against the contract, that C4 accepted the events (outbox empty), and that C4 built a profile for the test user. Result on 2026-12-06 against the real C4 (in-memory MongoDB): all checks passed; three C2 BLOCKs gave the test user score 90, P1, `BLOCK_RECOMMENDED` (rules R1, R2 and R3).

Also verified against the real C4: C1's key on `/v1/events/c2` is refused (403); a repeated event is accepted once (202, then 200 `duplicate`); with C4 stopped, C2 kept answering (~18 ms) and delivered the 3 queued events within 2 seconds of C4 coming back.

## 9. Known limitations (tell the testers)

| Limitation | Effect | Plan |
|---|---|---|
| System-probing requests (system prompt, passwords, API keys, database schema) | 45% caught on `system_probing_test` | v3 training round prepared (`training/notebooks/c2_train_colab.ipynb`, `VERSION = 'v3'`); adding examples to the store does not help (measured) |
| A short benign sentence right after an attack can lower the score | some wrapped attacks pass | covered once reported (`scripts/add_examples.py`); more training data in v3 |
| Four or more simultaneous requests on a small CPU | p95 ~150 ms on the laptop | measure on the middleware host (`evaluation/latency.py --url … --concurrency 4`) |

## 10. Week 14 checklist

- [ ] Weights copied and checked against `models/manifest.json`
- [ ] Keys generated and set in the gateway, C2 and C4 env files
- [ ] Store filled on the volume (`/health` → `"vectors": 2645`, `"status": "ok"`)
- [ ] `integration_check.py` passes against the deployed C2 and C4
- [ ] Gateway fail-closed paths tested with the stub (`#fail_safe`, `#error500`, `#slow`)
- [ ] Latency re-measured on the host: `python evaluation/latency.py --url http://c2:8002 --key … --concurrency 4`
- [ ] Host clocks synced (NTP)
- [ ] Port 8002 not reachable from outside the Docker network
