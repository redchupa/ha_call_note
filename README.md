# Call Note (통화 노트)

[![HACS Validate](https://github.com/redchupa/ha_call_note/actions/workflows/hacs.yml/badge.svg)](https://github.com/redchupa/ha_call_note/actions/workflows/hacs.yml)
[![Hassfest](https://github.com/redchupa/ha_call_note/actions/workflows/hassfest.yml/badge.svg)](https://github.com/redchupa/ha_call_note/actions/workflows/hassfest.yml)
[![Tests](https://github.com/redchupa/ha_call_note/actions/workflows/test.yml/badge.svg)](https://github.com/redchupa/ha_call_note/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/redchupa/ha_call_note?label=release)](https://github.com/redchupa/ha_call_note/releases)
[![License](https://img.shields.io/github/license/redchupa/ha_call_note)](LICENSE)

안드로이드 폰의 통화 녹음·음성 녹음을 Home Assistant 안에서 텍스트로 바꾸고, **키워드로 검색해서 그 말을 한 순간부터 바로 들을 수 있게** 해 주는 HACS 커스텀 통합입니다.

"그때 그 통화에서 계약금 얘기 언제 했지?" 같은 걸 찾고 싶어서 만들었습니다. 녹음은 쌓이는데 다시 듣지는 않게 되더라고요.

- 받아쓰기는 HA에 설치된 **음성 인식(STT) 엔티티**로 합니다. Whisper 앱 같은 로컬 엔진을 쓰면 녹음이 집 밖으로 나가지 않습니다.
- GPU나 다른 PC가 필요 없습니다. 대신 빠르지 않고, 천천히라도 끝까지 처리하는 쪽을 택했습니다.
- 몇 시간짜리 녹음도 처리할 수 있고, 중간에 HA를 재시작해도 하던 곳부터 이어서 합니다.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=redchupa&repository=ha_call_note&category=integration)

## 주요 기능

- **사이드바 패널 "통화 노트"** (관리자만 보임)
  - 키워드 검색: 띄어쓰기를 무시하고 찾습니다 (`냉장 고`로 검색해도 `냉장고`가 나옴). 결과에 녹음·시각·앞뒤 문맥이 나옵니다.
  - 결과를 누르면 그 문장 2초 전부터 재생됩니다. 긴 녹음도 파일 전체를 받지 않고 바로 그 위치로 갑니다.
  - 전체 대본을 시간과 함께 보여 주고, 재생 중인 문장을 강조합니다. 문장을 누르면 그 위치로 이동합니다.
  - 한 녹음 안에서 검색어가 나온 곳을 ▲▼로 옮겨 다니고, −10초·+10초·배속(1~2×) 버튼이 있습니다.
  - 녹음 목록을 통화·음성 메모·기타로 걸러 보고, 변환 상태(대기·변환 중·오류)를 확인할 수 있습니다.
- **처리 방식**
  - 감시 폴더를 주기적으로 확인하고, 동기화가 끝난(크기가 더 안 바뀌는) 파일만 등록합니다.
  - ffmpeg로 무음 구간을 찾아 5~30초 조각으로 나누고, 한 번에 한 조각씩 STT에 보냅니다. 그래서 처리 중에도 HA가 느려지지 않습니다.
  - **최신 녹음부터** 처리합니다. 예전 녹음이 수천 개 밀려 있어도 오늘 통화는 몇 분 안에 검색됩니다.
  - 원하면 정해진 시간대(예: 새벽 1시~7시)에만 처리하게 할 수 있습니다.
- **엔티티**: 처리 대기 수, 변환 완료 수, 진행률, 마지막 녹음 센서
- **액션**: `ha_call_note.rescan`(지금 폴더 확인), `ha_call_note.retranscribe`(한 녹음 다시 변환), `ha_call_note.retry_errors`(오류 난 녹음 다시 시도)
- **이벤트**: 녹음 하나가 끝나면 `ha_call_note_transcribed`

## 필요한 것

- Home Assistant 2025.12 이상
- 음성 인식(STT) 엔티티 1개 — 예: [Whisper 앱](https://github.com/home-assistant/addons/tree/master/whisper) (설정 → 앱에서 설치 후 Wyoming 통합 추가). 한국어 녹음이면 Whisper 앱에서 한국어를 잘 알아듣는 모델을 고르는 게 좋습니다.
- 녹음 파일이 HA에서 보이는 폴더 (아래 "녹음 파일 가져오기" 참고)

## 설치

1. 위 MY HACS 버튼을 누르거나, HACS → 오른쪽 위 메뉴 → 사용자 지정 저장소에 `https://github.com/redchupa/ha_call_note` (Integration)를 추가해 다운로드합니다.
2. Home Assistant를 재시작합니다.
3. 설정 → 기기 및 서비스 → 통합 추가에서 `Call Note`를 추가합니다.

| 항목 | 설명 |
|---|---|
| 음성 인식(STT) 엔티티 | 받아쓰기에 쓸 엔진. 클라우드 엔진을 고르면 녹음이 외부로 전송되니 로컬 엔진을 권장합니다. |
| 녹음 폴더 | 한 줄에 하나. 하위 폴더까지 확인합니다. 예: `/media/recordings` |
| 언어 | 기본 `ko` |
| 폴더 확인 간격 | 분 단위, 기본 10분 |
| 처리 시작·종료 시각 | 같은 값이면 시간 제한 없이 처리 |
| 대본 DB 저장 폴더 | 기본 `/config/ha_call_note`. 이 폴더가 백업에 들어가면 대본도 백업에 들어갑니다. |

설정은 나중에 통합의 "구성"에서 바꿀 수 있습니다.

## 녹음 파일 가져오기

폰의 녹음 폴더를 HA가 읽을 수 있는 곳으로 동기화하면 됩니다. 방법은 자유입니다.

- **HA Samba 앱**으로 HA의 `media` 공유에 올리기 (FolderSync, Syncthing 같은 동기화 앱)
- **NAS에 올리고 HA에서 연결**: 설정 → 시스템 → 스토리지 → 저장소 추가(용도: 미디어)로 NAS 공유 폴더를 붙이면 `/media/<이름>`으로 보입니다. 이때 **읽기 전용 계정**을 따로 만들어 쓰는 걸 권장합니다. 이 통합은 원본을 읽기만 하지만, 계정 자체가 읽기만 가능하면 더 안심이 됩니다.

파일 이름으로 종류·상대·날짜를 알아냅니다 (삼성 기본 녹음 이름 기준).

| 파일 이름 예 | 종류 | 상대 / 시각 |
|---|---|---|
| `통화 홍길동_260102_030405.m4a` | 통화 | 홍길동 / 2026-01-02 03:04:05 |
| `통화 녹음 010-0000-0000_260102_030405.m4a` | 통화 (예전 One UI) | 번호 / 날짜·시각 |
| `음성 260102_030405.m4a` | 음성 메모 | 날짜·시각 |
| 그 밖의 이름 | 기타 | 파일 수정 시각 |

지원 형식: m4a, mp3, amr, 3gp, aac, ogg, opus, wav, flac. 패널 재생은 브라우저가 지원하는 형식만 됩니다 (amr·3gp는 브라우저에 따라 재생이 안 될 수 있음).

## 처리 속도

STT 엔진과 HA 기기 성능에 따라 크게 다릅니다. 참고로 인텔 N95 미니 PC + Whisper 앱(한국어 CTC 모델)에서 39분 통화가 약 3분 반 걸렸습니다 (실시간의 약 11배). 녹음이 수천 개면 처음 한 번은 하루 이틀 걸릴 수 있고, 그 뒤로는 새 녹음만 처리합니다.

음성 비서와 같은 STT 엔진을 쓰면, 밀린 녹음을 처리하는 동안 음성 명령 응답이 조금 늦어질 수 있습니다. 그럴 땐 처리 시간대를 새벽으로 정해 두세요.

## 개인정보·보안

- 통화 녹음에는 **상대방의 목소리와 대화 내용**이 들어 있습니다. 녹음·보관·활용과 대본 공유는 사용하는 분 책임이며, 상대방의 사생활을 꼭 고려해 주세요.
- 패널·녹음 재생·검색은 **HA 관리자만** 쓸 수 있습니다.
- 패널의 오디오 주소는 HA가 서명한 임시 주소(6시간)로, 그 녹음 하나만 열 수 있습니다. 감시 폴더 밖의 파일은 열리지 않습니다.
- 원본 녹음은 읽기만 하고 지우거나 옮기지 않습니다. 대본 DB를 지워도 다시 처리하면 복구됩니다.
- 로그에 대본 내용을 남기지 않습니다.

## 한계

- 누가 말했는지(화자 구분)는 나누지 않습니다.
- 이동은 조각(5~30초) 단위입니다. 그래서 검색 결과를 누르면 그 조각 2초 전부터 재생합니다.
- 받아쓰기 정확도는 STT 엔진에 달려 있습니다. 통화 음질이 나쁘면 틀린 글자가 꽤 나옵니다.

## ☕ 후원

유용하게 쓰고 계시다면 커피 한 잔으로 응원해 주세요 ☕
프로젝트를 꾸준히 유지하고 개선하는 데 큰 힘이 됩니다.

<table>
  <tr>
    <td align="center">
      <b>Toss (토스)</b><br/>
      <img src="https://raw.githubusercontent.com/redchupa/ha_call_note/main/images/toss-donation.png" alt="Toss 후원 QR" width="200"/>
    </td>
    <td align="center">
      <b>PayPal</b><br/>
      <img src="https://raw.githubusercontent.com/redchupa/ha_call_note/main/images/paypal-donation.png" alt="PayPal 후원 QR" width="200"/>
    </td>
  </tr>
</table>

<p align="center">
  <a href="https://github.com/sponsors/redchupa"><img src="https://img.shields.io/badge/GitHub_Sponsors-❤️-pink?style=for-the-badge&logo=githubsponsors" alt="GitHub Sponsors"></a>
  <a href="https://www.paypal.com/redchupa"><img src="https://img.shields.io/badge/PayPal-후원-00457C?style=for-the-badge&logo=paypal&logoColor=white" alt="PayPal"></a>
</p>

도움이 되셨다면 저장소 우측 상단 ⭐ Star도 한 번 눌러 주세요.

<details>
<summary><b>English summary</b></summary>

**Call Note** transcribes Android call and voice recordings inside Home Assistant and lets you search them by keyword, then play the recording from the exact moment the word was said.

- Speech-to-text runs through any HA `stt` entity. With a local engine such as the Whisper app, recordings never leave your home. No GPU or second machine needed; it is slow but finishes, even for multi-hour recordings, and resumes after a restart.
- Recordings are split at silences into 5–30 s pieces with ffmpeg and sent one piece at a time, so HA stays responsive. Newest recordings are processed first. Optional working hours.
- Admin-only sidebar panel: space-insensitive keyword search with context, click a hit to play from two seconds before it, timed transcript with the current line highlighted, jump between matches, skip and speed buttons.
- Audio is served through a signed, short-lived URL for one recording at a time, and only files inside the watched folders can be played. Originals are read only. Transcript text is never logged.
- Sensors (queue, transcribed, progress, last recording), actions (`rescan`, `retranscribe`, `retry_errors`) and the `ha_call_note_transcribed` event.
- File names follow Samsung's defaults (`통화 <name>_YYMMDD_HHMMSS.m4a` for calls, `음성 YYMMDD_HHMMSS.m4a` for voice notes); anything else is listed as "other" with the file time.

Install via HACS as a custom repository (Integration), restart, then add **Call Note** under Settings → Devices & services. Recording and storing calls, and sharing transcripts, is your responsibility — please respect the other party's privacy.

</details>
