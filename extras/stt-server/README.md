# 다른 PC에서 돌리는 받아쓰기 서버용 스크립트

통합 자체는 모델을 돌리지 않습니다. 이 폴더는 **Wyoming Faster Whisper 서버를 직접 돌리는 PC**(예: GPU가 있는 데스크탑)에 두고 쓰는 보조 스크립트입니다. 쓰지 않아도 통합은 그대로 동작합니다.

| 파일 | 하는 일 |
| --- | --- |
| `run_quiet.py` | 받아쓴 글을 로그에 남기지 않고 `wyoming_faster_whisper`를 시작합니다. `speaker/model.onnx`가 있으면 화자 구분도 켭니다 |
| `speakers.py` | 화자 구분. 여러 녹음에 가장 많이 나오는 목소리를 "나"로 배운 뒤, 말이 끊기는 곳마다 `[me]` / `[them]` 표시를 붙입니다 |
| `embed_server.py` | 의미 검색용 임베딩 서버 (OpenAI `/v1/embeddings` 형식, fastembed, CPU) |
| `supervise.py` | 서버가 죽거나 응답이 없으면 다시 띄우고, 도는 동안 PC가 잠들지 않게 합니다 |

## 화자 구분

1. 서버의 파이썬 환경에 `sherpa-onnx`를 설치합니다.
2. [k2-fsa/sherpa-onnx 릴리스](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models)에서 화자 임베딩 모델(예: `wespeaker_en_voxceleb_resnet34_LM.onnx`)을 받아 `speaker/model.onnx`로 둡니다.
3. `run_quiet.py`로 서버를 시작합니다. 처음에는 표시 없이 목소리만 배웁니다(말소리 10분쯤). 배운 목소리는 `speaker/owner.npy`에 숫자로만 저장됩니다.
4. 환경 변수 `CALLNOTE_SPEAKERS=1`을 주고 다시 시작하면 그때부터 받아쓴 글에 표시가 붙습니다.

통화 녹음은 보통 두 목소리가 한 채널에 섞여 있어서 표시는 **추정**입니다. 짧은 맞장구나 겹쳐 말한 곳은 틀릴 수 있습니다. 구분 기준은 `speaker/threshold.txt`(기본 0.4)로 바꿀 수 있습니다. 음성 메모처럼 혼자 말한 녹음은 거의 모두 "나"로 나오는 것이 정상입니다.

## 의미 검색

1. 서버의 파이썬 환경에 `fastembed`를 설치합니다.
2. `allow.txt`에 Home Assistant의 주소를 한 줄 적습니다. 여기 적힌 주소와 이 PC 자신에게만 답합니다.
3. `embed_server.py`를 실행합니다 (기본 포트 10301, 모델 `intfloat/multilingual-e5-large`). 방화벽은 Home Assistant 주소에서 오는 접속만 열어 두세요.
4. 통합 옵션의 "임베딩 서버 주소"에 `http://<이 PC>:10301/v1/embeddings`를 넣습니다.

대본이 이 서버로 전송되므로 **내 네트워크 안의 서버만** 쓰세요. 서버는 글을 저장하거나 로그에 남기지 않습니다.

## 다시 채점 (rerank)

`embed_server.py`는 `/v1/rerank`에도 답합니다 (`{"query": "...", "documents": ["...", ...]}` → 문서마다 0~1 점수). 처음 요청받을 때 `BAAI/bge-reranker-v2-m3` 모델을 내려받아 CPU로 돌립니다 (약 2.3GB, 후보 90개에 10~20초). Call Note 옵션의 "의미 검색 다시 채점 서버 주소"에 `http://<이 PC>:10301/v1/rerank`를 넣으면 뜻 검색이 관련 없는 녹음을 결과에서 뺍니다. 더 빠른 대신 조금 덜 정확한 `BAAI/bge-reranker-v2-m3-int8`은 환경 변수 `CALLNOTE_RERANK_MODEL`로 고를 수 있습니다.

## 일이 끝나면 PC 끄기 (선택)

`embed_server.py`는 `POST /v1/power/off`를 받으면 60초 뒤에 이 PC를 끕니다 (Windows). `allow.txt`에 적힌 주소의 요청만 받고, 누가 로그인해 있으면 `409`로 거절합니다. Call Note 옵션의 "일이 끝나면 자동으로 끄기"에 `http://<이 PC>:10301/v1/power/off`를 넣고, "엔진 PC 자동으로 켜기"에 이 PC의 MAC 주소를 넣으면 됩니다. Call Note는 자기가 Wake-on-LAN으로 켠 경우에만 이 요청을 보냅니다.

- PC의 BIOS와 랜카드 설정에서 Wake-on-LAN을 켜 두어야 합니다.
- 로그인하지 않아도 서버가 시작되게 하세요 (예: 작업 스케줄러의 "시스템 시작 시" 트리거).
- 이 기능을 막으려면 환경 변수 `CALLNOTE_POWER_OFF=0`으로 서버를 실행합니다.
