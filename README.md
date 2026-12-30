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
  - **날짜로 찾기**: 오늘·최근 7일·이번 달·올해 버튼, 또는 시작~끝 날짜를 직접 고릅니다. 내용 검색과 함께 쓸 수 있습니다.
  - **이름으로 찾기**: 검색창의 "이름"을 고르면 파일 이름·상대 이름·한 줄 제목·요약·내 메모에서 찾습니다 (전화번호 일부도 됩니다).
  - **여러 단어로 찾기**: "보일러 수리"처럼 띄어 쓰면 두 말이 모두 나온 녹음만 찾고, 각 말이 나온 곳을 보여 줍니다.
  - **상대별 모아 보기**: "상대별"을 누르면 누구와 몇 번, 언제 마지막으로, 모두 얼마나 통화했는지 보이고, 한 명을 누르면 그 사람 녹음만 봅니다.
  - **상대별 요약 카드**: 한 명을 고르면 목록 위에 그 사람 카드가 나옵니다. 통화 횟수·기간·주로 어떤 종류의 통화인지, 최근 통화에서 나온 할 일·약속, 최근 통화 제목이 보이고, Claude로 다듬을 때 써 둔 "이 상대와의 통화 요약"도 함께 보입니다.
  - **뜻으로 찾기 (선택)**: 내 네트워크의 임베딩 서버를 연결하면 검색창에 "뜻"이 생깁니다. 낱말이 달라도 그 얘기를 한 녹음을 찾습니다. 뜻이 가까운 대목과 질문의 낱말이 나온 녹음을 후보로 모은 뒤, 다시 채점 서버(선택)가 후보를 질문과 하나씩 맞춰 보고 관련 없는 녹음은 결과에서 뺍니다. 그래서 맞는 녹음이 없으면 "찾지 못했어요"라고 나옵니다. 결과에는 "관련 높음 / 관련 있음"이 붙고, 누르면 가장 잘 맞는 대목부터 재생됩니다. 잘 찾는 법은 아래 "뜻으로 찾기 잘 쓰는 법"을 보세요.
  - **화자 표시**: 받아쓰기 서버가 목소리를 구분해 주면 대본 줄마다 "나"·"상대"가 표시됩니다 ([서버용 스크립트](extras/stt-server/README.md)). 표시는 검색에 영향을 주지 않습니다.
  - **별표와 메모**: 중요한 녹음에 별표를 붙여 따로 모아 보고, 녹음마다 내 메모를 적어 둘 수 있습니다.
  - **직접 고치기**: 대본 줄 옆의 연필을 누르면 그 줄을 들으면서 직접 고칠 수 있습니다. 직접 고친 줄은 사전이나 Claude 다듬기가 덮어쓰지 않고, 고친 말로 검색됩니다. 원문은 그대로 남아 "원문으로"를 누르면 되돌아갑니다.
  - **편집 편의**: 편집 중인 줄만 반복해서 듣기, 저장하고 바로 다음 줄로 넘어가기(Tab), 한 녹음 안에서 찾아 바꾸기.
  - **내보내기**: 녹음 하나의 제목·요약·할 일·메모·대본을 글로 복사하거나 글 파일로 받습니다.
  - **음성 파일 받기**: 재생기 위의 `MP3 받기`를 누르면 녹음을 MP3로 바꿔 내려받고, `원본 받기`를 누르면 원본 파일을 그대로 내려받습니다. 변환은 HA 서버 안에서 하며, 만든 MP3는 한 시간쯤 뒤 서버에서 지워집니다. 서버에 있는 원본은 바뀌지 않습니다.
  - **사전 추천**: 같은 식으로 두 번 넘게 고친 말을 찾아 단어 사전에 넣을 후보로 보여 줍니다.
  - **자동 백업**: 제목·교정·메모·사전이 든 DB를 하루 한 번 `backups` 폴더에 복사하고 최근 7개를 남깁니다.
  - **자주 틀리는 단어 사전**: 받아쓰기가 늘 똑같이 틀리는 말(예: 직비 → 지그비)을 등록하면 대본에서 바로 고쳐 보여 주고, 바른 말로도 검색됩니다. 원문은 그대로 남고, 사전에서 지우면 되돌아갑니다.
  - **테마**: HA 테마를 따르거나 라이트·다크·종이·숲·밤하늘·고대비 중에 고를 수 있고, 글자 크기도 4단계로 바꿉니다. 고른 값은 그 브라우저에 기억됩니다.
- **Claude로 다듬기 (선택)**
  - 녹음마다 **한 줄 제목**(무슨 일로 한 통화인지), **2~3문장 요약**, 통화에서 약속된 **할 일**을 붙이고, 받아쓰기 오류를 고친 **교정본**을 따로 저장합니다. 설정에서 할 일 목록(`todo` 엔티티)을 골라 두면 할 일이 그 목록에도 들어갑니다. 원문은 그대로 남고, 패널에서 "원문 보기"로 비교할 수 있습니다.
  - Claude API 키를 쓰지 않습니다. 내 PC의 Claude Code 세션이 [스킬 문서](claude/SKILL.md)대로 대본을 읽고 다듬습니다 (세션 사용량으로 동작). 자세한 내용은 아래 "Claude로 다듬기"를 보세요.
- **처리 방식**
  - 감시 폴더를 주기적으로 확인하고, 동기화가 끝난(크기가 더 안 바뀌는) 파일만 등록합니다.
  - ffmpeg로 무음 구간을 찾아 5~30초 조각으로 나누고, 한 번에 한 조각씩 STT에 보냅니다. 그래서 처리 중에도 HA가 느려지지 않습니다. 긴 쉼이 없으면 말 사이 짧은 숨 자리에서 잘라, 단어가 반으로 잘리는 일을 줄입니다.
  - STT가 한 조각을 끝내 못 알아들으면 빈 줄로 묻어 두지 않고 "못 알아들은 곳"으로 표시합니다. 대기열이 비면 그 조각만 다시 시도합니다 (최대 3번).
  - **항상 최신 녹음부터** 처리합니다. 예전 녹음이 수천 개 밀려 있어도 오늘 통화는 몇 분 안에 검색됩니다. 긴 옛 녹음을 변환하던 중에 새 녹음이 들어와도 새 녹음을 먼저 하고, 하던 녹음은 멈춘 조각부터 이어 갑니다.
  - 원하면 정해진 시간대(예: 새벽 1시~7시)에만 처리하게 할 수 있습니다.
- **선택 기능 (설정에서 켬, 기본은 모두 꺼짐)**
  - **일정을 캘린더로**: 캘린더를 골라 두면, 다듬을 때 찾은 날짜가 분명한 약속이 그 캘린더에 들어갑니다. 최근 녹음(기본 24시간 안)에서 나온, 아직 지나지 않은 일정만 넣습니다.
  - **중요 통화 알림**: 알림 받을 곳을 목록에서 골라 두면(여러 곳 가능), 최근 녹음(기본 24시간 안)이 정한 점수(기본 76점) 이상으로 판정됐을 때 제목과 할 일을 한 번 보냅니다. 휴대폰 알림은 제조사의 알림 서버를 거치므로, 제목이 밖으로 나가는 것이 싫으면 켜지 마세요.
  - **최근 녹음만 보내기**: 할 일·일정·알림은 녹음한 지 정한 시간(기본 24시간, 1시간~1년) 안의 녹음에서만 보냅니다. 오래된 통화를 한꺼번에 다듬어도 지난 약속이 목록과 캘린더에 쌓이지 않습니다. 이 시간과 할 일 목록·캘린더·알림 받을 곳·알림 점수는 패널 오른쪽 위 톱니바퀴에서도 바꿀 수 있고, 바꿔도 받아쓰기가 멈추지 않습니다.
  - **휴대폰 화면**: 휴대폰에서 녹음을 열면 요약·할 일·대본이 한 페이지로 이어져 아래로 내려 볼 수 있고, 재생기는 화면 위에 붙어 있습니다. 창이 낮은 PC 화면에서도 대본 칸이 너무 작아지면 같은 방식으로 바뀝니다. 목록 위의 조건(중요도·종류·발신수신·정리함·상대별·날짜)은 `조건 ▾` 버튼 하나로 접혀 있고 켜 둔 조건 수가 표시됩니다. 중요도·종류 바꾸기와 정리·삭제 버튼도 한 줄로 접혀 있어 대본이 바로 보입니다. 휴대폰의 뒤로 버튼은 목록으로 돌아갑니다.
  - **실수 방지**: 줄을 고치다가 다른 줄·다른 녹음으로 넘어가면 고치던 내용을 먼저 저장합니다. `이 녹음에서 모두 바꾸기`는 몇 줄이 바뀌는지 보여 주고 한 번 더 눌러야 실행됩니다. 저장·복사 결과와 실패는 화면 아래 알림으로 보입니다. 재생을 따라 내려가는 기능은 직접 화면을 움직이거나 글을 쓰는 동안 잠시 멈춥니다.
  - **한 번만 보내기**: 한 번 넣은 할 일·일정은 다듬기를 다시 하거나 다시 받아써도 또 들어가지 않습니다. 목록·캘린더·알림이 잠시 안 돼서 못 넣은 것은 다음에 다시 보냅니다.
  - **정리함 자동 비우기**: 날수(7일 이상)를 적어 두면, 정리함에 들어간 지 그만큼 지난 녹음의 **음성 파일만** 지웁니다. 대본·제목·요약은 남습니다. 별표·내 메모가 있거나 점수를 직접 준 녹음은 지우지 않습니다. 정리함에서 꺼냈다 다시 넣으면 날수를 처음부터 셉니다. 지운 파일은 되돌릴 수 없습니다.
- **엔티티**: 처리 대기 수, 변환 완료 수, 진행률, 마지막 녹음 센서
- **액션**: `ha_call_note.rescan`(지금 폴더 확인), `ha_call_note.retranscribe`(한 녹음 다시 변환), `ha_call_note.retry_errors`(오류 난 녹음과 끝내 못 알아들은 조각 다시 시도)
- **이벤트**: 녹음 하나가 끝나면 `ha_call_note_transcribed`

### 중요도와 정리함

다시 볼 필요가 없는 녹음(광고·스팸·잘못 걸린 전화·아무 말도 없는 녹음)이 목록을 채우지 않게 합니다.

- **중요도 100점**: Claude로 다듬을 때 녹음마다 여섯 항목(돈·계약 25, 약속·기한 20, 다시 찾을 정보 20, 상대의 중요도 15, 다시 구하기 어려움 10, 내용의 양 10)을 따로 채점해 더합니다. 목록에 점수가 보이고, 녹음을 열면 항목별 점수가 보입니다. 점수를 직접 고쳐 쓸 수 있고, 직접 정한 값은 다시 바뀌지 않습니다.
- **중요도 필터**: 검색창 아래에서 "90점 이상"부터 "10점 이상"까지 골라 그 점수 이상만 봅니다. 내용 검색에도 같이 적용됩니다.
- **종류(카테고리)**: 업무, 거래처·영업, 내 가게·쇼핑몰, 금융·보험, 관공서·행정, 병원·건강, 가족, 육아·학교, 지인, 집·부동산·수리, 아파트·단체, 차량, 예약·방문, 쇼핑·구매, 고객센터·AS, 택배·배달, 메모·아이디어, 잘못 걸린 전화, 광고, 스팸, 내용 없음, 기타 가운데 하나가 붙고, 그 아래 **세부 종류**(약 100가지)가 하나 더 붙을 수 있습니다. 예: 내 가게·쇼핑몰 › 도매처·공급처에 문의 / 고객의 재고·상품 문의 / 고객의 교환·환불, 아파트·단체 › 동대표·입주자대표회의 / 관리사무소. "종류" 선택 상자에서 큰 종류나 세부 종류를 골라 그것만 보고 검색할 수 있고(몇 건인지 표시), 녹음을 열어 직접 바꿀 수 있습니다.
- **발신·수신**: 통화마다 내가 건 전화(↗ 발신)인지 받은 전화(↙ 수신)인지 표시합니다. 녹음 파일에는 이 정보가 없어서 추정입니다. 화자 표시가 있는 통화는 첫 마디로 먼저 추정하고(물음표가 붙습니다: 받은 사람이 먼저 "여보세요"라고 하고, 건 사람이 용건을 꺼냅니다), Claude로 다듬을 때 내용을 보고 다시 판단합니다. 틀렸으면 녹음을 열어 선택 상자에서 바로 고칠 수 있고, 직접 고친 값은 자동 판단이 덮어쓰지 않습니다. "발신·수신" 선택 상자로 한쪽만 골라 볼 수 있습니다.
- **정리함**: 15점 이하를 받은 녹음과 아무 말도 없는 녹음은 자동으로 정리함에 들어가 목록과 검색에서 빠집니다. 파일은 그대로 있고, "정리함" 버튼으로 보고 다시 꺼낼 수 있습니다. 별표한 녹음과 한 번 꺼낸 녹음은 자동으로 들어가지 않습니다.
- **번호별 규칙**: 저장되지 않은 번호가 광고·스팸으로 세 번 판정되면 그 번호의 녹음은 이후 받아쓰자마자 정리함으로 갑니다 (다듬기도 건너뜀). 연락처에 저장된 이름에는 자동 규칙이 생기지 않습니다. 녹음을 열거나 상대 카드에서 "항상 정리함으로"·"항상 중요"(76점 이상으로 올리고 정리함에 넣지 않음)를 직접 정할 수 있고, "규칙 없음"으로 되돌리면 자동 규칙도 다시 생기지 않습니다.
- **음성 파일 삭제**: 녹음을 열어 "음성 파일 삭제"를 누르면 음성만 지우고 대본을 남길지, 대본까지 지울지 고릅니다. 정리함에서는 "정리함의 음성 파일 모두 삭제"로 한 번에 지울 수 있고, 지우기 전에 몇 개·얼마나 되는지 보여 줍니다. 녹음 폴더가 읽기 전용이면 지워지지 않습니다. 동기화 앱이 같은 파일을 다시 올리면 다음 확인 때 다시 지웁니다.

Importance (1-100, the sum of six scored parts) and one of 20 categories come from the refine step, and both can be used as filters; recordings scoring 15 or lower and silent recordings are put away (out of the list and the search, files untouched). Audio files are deleted only when you press the delete button.

## 뜻으로 찾기 잘 쓰는 법

"뜻"은 **무슨 얘기를 했는지**로 찾는 검색입니다. 정확한 낱말이 기억나지 않을 때 씁니다.

| 이렇게 적으면 잘 찾습니다 | 이유 |
| --- | --- |
| `치과 예약 변경` | 무슨 일이었는지만 짧게 |
| `택배가 안 와서 문의` | 상황을 그대로 |
| `보험료가 올랐다는 안내` | 통화에서 오간 말에 가깝게 |
| `재고 있는지 물어봄` | 한 가지 주제만 |
| `계약금 언제 보낼지` | 통화에서 정한 것 |
| `아이 열나서 어린이집에서 온 전화` | 누가 왜 걸었는지 |

| 이렇게 적으면 잘 못 찾습니다 | 대신 |
| --- | --- |
| `이사 날짜를 정한 통화` | 끝의 "통화·전화·얘기"는 자동으로 떼지만, `이사 날짜 정하기`처럼 주제만 적는 편이 낫습니다 |
| `홍길동` , `010-0000-0000` | 이름·번호는 "이름" 검색 |
| `냉장고` 한 낱말 | 낱말 하나는 "내용" 검색이 빠르고 정확합니다 |
| `지난달에 중요한 전화` | 날짜·중요도는 날짜 칩과 "중요도" 선택 상자로 거르고, 검색어에는 주제만 |
| `병원 예약하고 택배 문의하고 보험` | 주제를 하나씩 따로 검색 |

- 결과가 없다고 나오면 정말 그 얘기를 한 녹음이 (아직) 없다는 뜻입니다. 아직 받아쓰지 않은 녹음, 정리함에 있는 녹음은 찾지 않습니다.
- 받아쓰기가 틀린 낱말은 뜻 검색도 놓칠 수 있습니다. Claude로 다듬은 녹음은 제목·요약까지 함께 찾아서 훨씬 잘 맞습니다.
- 다시 채점 서버가 없으면 결과가 "대략적인 순서"로만 나옵니다. `extras/stt-server/`의 서버는 임베딩과 다시 채점을 함께 합니다.

## 꺼짐·재시작에 대비한 안전장치

- **음성 인식 엔진이 꺼졌을 때**: 받아쓰던 조각을 실패로 남기지 않고 엔진이 돌아올 때까지 기다렸다가 그 조각부터 이어서 합니다. 전원이 갑자기 끊겨 응답이 없는 경우에도 조각마다 시간 제한이 있어 멈춰 있지 않습니다. 패널 위쪽에 "엔진이 꺼져 있어 기다리는 중"이 표시됩니다.
- **예비 엔진 (선택)**: 설정에서 예비 음성 인식 엔티티를 고르면, 주 엔진이 15분 넘게 꺼져 있을 때 최근 7일 녹음만 예비 엔진으로 먼저 받아씁니다. 주 엔진이 돌아오면 그 녹음들을 자동으로 다시 받아씁니다.
- **다른 PC의 엔진·서버가 꺼져 있는 동안**: 예비 엔진이 받아쓴 최근 7일 녹음은 주 엔진을 기다리지 않고 바로 다듬기 대상이 되어 제목·할 일·일정·알림이 제때 나갑니다. 주 엔진이 돌아오면 다시 받아쓰고 다시 다듬지만, 이미 보낸 할 일·일정·알림은 다시 보내지 않습니다. 뜻으로 찾기는 서버가 꺼져 있으면 5초 안에 포기하고 질문의 낱말이 들어간 녹음을 대신 보여 주며, 그렇게 찾았다고 화면에 표시합니다.
- **엔진 PC 자동으로 켜고 끄기 (선택)**: 옵션에 그 PC의 MAC 주소를 넣으면, 받아쓸 녹음이 기다리는데 엔진이 응답하지 않을 때 Wake-on-LAN 신호로 켭니다 (5분 간격으로 4번까지, 안 켜지면 2시간 쉬었다가 다시). 종료 요청 주소도 넣으면 일이 끝나고 10분 뒤에 꺼 달라고 요청합니다. 이 통합이 직접 켠 경우에만 요청하고, 사용자가 켜 둔 PC는 건드리지 않습니다. 켜는 동안에는 예비 엔진이 끼어들지 않고, 15분이 지나도 안 켜질 때만 예비 엔진이 받아씁니다. 작업 허용 시간 밖에는 켜지 않습니다. 뜻 검색만으로는 PC를 켜지 않습니다.
- **Home Assistant 재시작**: 조각 단위로 저장하므로 받아쓰기도, 다시 받아쓰기도 멈춘 조각부터 이어집니다.
- **녹음 폴더가 사라졌을 때**: 네트워크 저장소가 연결되지 않아 폴더가 비어 보이면 녹음을 오류로 표시하지 않고 기다립니다. 파일 하나만 없어진 경우에는 그 녹음만 "파일 없음"으로 두고, 파일이 다시 보이면 자동으로 대기열에 넣습니다.
- **DB 손상**: 시작할 때 DB를 검사합니다. 손상됐으면 그 파일을 `notes.db.broken-…` 이름으로 남겨 두고 가장 최근의 정상 백업으로 되돌린 뒤 알림을 띄웁니다. 매일 만드는 백업도 검사를 통과해야 저장됩니다.
- **다시 받아쓰기 전 보관본**: 대본을 대량으로 바꾸기 전에 자동 정리에서 지워지지 않는 백업(`notes-keep-before-redo.db`)을 하나 남깁니다. 새 엔진이 빈 답을 내면 예전에 받아쓴 말은 지우지 않습니다.
- **엔진이 보낸 글 검사**: 한 조각의 글이 지나치게 길면 자르고, 같은 구절이 다섯 번 넘게 반복되면(Whisper가 가끔 그럽니다) 한 번으로 줄입니다.
- **폴더 제한**: Home Assistant 설정 폴더, 시스템 폴더, 최상위 폴더는 녹음 폴더로 지정할 수 없습니다. 삭제는 녹음 폴더 안의 오디오 파일에만 동작합니다.

Safeguards: per-piece time limits and waiting while the engine is off, an optional stand-in engine for recent recordings, resuming after restarts, waiting while a network share is unmounted, automatic restore of a damaged database from the newest good backup, and refusing to watch system folders.

## 엔진을 바꾼 뒤 다시 받아쓰기

더 정확한 음성 인식 엔진으로 바꿨다면(예: 다른 PC에서 돌리는 Whisper large 모델을 Wyoming으로 연결), 예전 엔진이 받아쓴 녹음을 새 엔진으로 다시 받아쓸 수 있습니다.

```bash
python tools/call_note_refine.py redo        # 몇 건인지만 확인
python tools/call_note_refine.py redo --go   # 대기열에 넣기
```

- 예전 대본은 새 대본이 완성될 때까지 그대로 남아 있어 그동안에도 검색됩니다.
- 직접 고친 줄, 별표, 메모, 직접 정한 중요도는 유지됩니다. 제목과 요약은 새 대본 기준으로 다시 붙습니다.
- 최신 녹음부터 처리하고, 엔진이 꺼져 있으면 켜질 때까지 기다렸다가 이어서 합니다.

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

## Claude로 다듬기

Whisper 같은 STT는 소리만 듣고 받아쓰기 때문에, 통화 전체의 맥락을 알면 바로잡을 수 있는 실수(비슷한 발음, 사람·가게 이름, 금액)가 남습니다. 무음 구간에서 "시청해 주셔서 감사합니다" 같은 문장을 지어내기도 합니다. 이 단계는 Claude Code가 녹음 하나의 대본 전체를 읽고 세 번에 걸쳐 고칩니다.

1. **맥락 잡기**: 전체를 다 읽고 용건, 자주 나오는 이름, 숫자 정보를 정리합니다. 다 읽기 전에는 고치지 않습니다.
2. **교정 초안**: 잘못 들린 말, 이름 표기, 띄어쓰기만 고치고, 지어낸 문장은 숨깁니다. 요약이나 말투 다듬기는 하지 않습니다.
3. **검증**: 고친 줄마다 원문과 비교해 소리도 비슷하지 않고 맥락 근거도 없으면 되돌립니다. 고친 대본으로 한 번 더 훑어 이름·숫자를 통일하고, 더 바뀌는 게 없으면 멈춥니다.

LLM에게 받아쓰기를 고치게 하면 들리지 않은 말을 지어내는 "과잉 교정"이 가장 큰 위험이라는 연구가 많습니다. 그래서 2단계와 3단계는 "확신 없으면 원문 유지", "고친 근거 확인"에 무게를 뒀습니다.

### 쓰는 법

1. HA 관리자 계정으로 장기 토큰을 만듭니다 (프로필 → 보안 → 장기 액세스 토큰).
2. PC에 Python과 `aiohttp`, Claude Code를 준비하고, 환경변수 `CALL_NOTE_HA_URL`(예: `http://homeassistant.local:8123`)과 `CALL_NOTE_HA_TOKEN`을 넣습니다.
3. 이 레포의 `claude/SKILL.md`를 Claude Code 스킬로 등록하거나, 세션에서 "claude/SKILL.md대로 통화 노트 5건 다듬어 줘"라고 요청합니다.

도우미 스크립트 `tools/call_note_refine.py`는 HA와 대본 파일을 주고받기만 하고, 다른 곳으로는 아무것도 보내지 않습니다. 저장이 끝나면 PC에 남은 대본 파일을 지웁니다. 제목과 교정본을 지우고 싶으면 `python tools/call_note_refine.py clear <번호>`를 쓰면 됩니다.

> 대본은 Claude Code 세션(Anthropic 서비스)으로 전달됩니다. 녹음이 집 밖으로 나가지 않기를 원하면 이 단계는 쓰지 마세요. 받아쓰기·검색·재생은 이 단계 없이 모두 동작합니다.

## 개인정보·보안

- 통화 녹음에는 **상대방의 목소리와 대화 내용**이 들어 있습니다. 녹음·보관·활용과 대본 공유는 사용하는 분 책임이며, 상대방의 사생활을 꼭 고려해 주세요.
- 패널·녹음 재생·검색은 **HA 관리자만** 쓸 수 있습니다.
- 패널의 오디오 주소는 HA가 서명한 임시 주소(6시간)로, 그 녹음 하나만 열 수 있습니다. 감시 폴더 밖의 파일은 열리지 않습니다.
- 원본 녹음은 읽기만 하고 옮기지 않습니다. 지우는 것은 패널에서 직접 "음성 파일 삭제"를 눌렀을 때와, 설정에서 "정리함 자동 비우기" 날수를 직접 적어 켰을 때뿐입니다 (기본은 꺼짐). 지운 파일은 되돌릴 수 없습니다.
- 뜻으로 찾기를 켜면 대본이 설정한 임베딩 서버로 전송됩니다. 다시 채점 서버를 설정하면 검색할 때마다 질문과 후보 대목(최대 수십 개)이 그 서버로도 전송됩니다. 둘 다 내 네트워크 안의 서버만 쓰세요. 벡터는 `vectors.db`에 따로 저장되고 언제든 지우고 다시 만들 수 있습니다.
- 캘린더·알림·할 일 목록으로 보내는 것은 제목·할 일·일정 제목뿐이고, 설정에서 고른 경우에만 보냅니다.
- 로그에 대본 내용을 남기지 않습니다.

## 한계

- 화자 표시는 목소리로 한 추정입니다. 통화 녹음은 두 목소리가 한 채널에 섞여 있어 짧은 맞장구나 겹친 말은 틀릴 수 있습니다. 받아쓰기 서버가 표시를 붙여 주지 않으면 표시 없이 보입니다.
- 뜻으로 찾기는 임베딩 서버가 켜져 있을 때 제대로 됩니다. 꺼져 있으면 질문의 낱말이 들어간 녹음만 보여 주고(내용·이름 검색은 그대로), 벡터 만들기는 서버가 돌아오면 이어서 합니다.
- 이동은 조각(5~30초) 단위입니다. 그래서 검색 결과를 누르면 그 조각 2초 전부터 재생합니다.
- 받아쓰기 정확도는 STT 엔진에 달려 있습니다. 통화 음질이 나쁘면 틀린 글자가 꽤 나옵니다. "Claude로 다듬기"로 일부는 바로잡을 수 있지만, 아예 안 들린 말은 되살리지 못합니다.
- Claude로 다듬기는 세션 사용량을 씁니다. 녹음이 수천 개면 여러 번에 나눠 돌려야 합니다.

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
- Search by date range (today, 7 days, month, year or custom) and by file name / other party / title. Six panel themes plus "follow HA", and four text sizes.
- Optional Claude Code step (no API key: it runs in your own Claude Code session, see `claude/SKILL.md`): a one-line title per recording and a corrected transcript in three passes (read for context, draft fixes, verify each fix against the raw text and revert unsupported ones). Raw text is kept and searchable; the panel can show either.
- Sensors (queue, transcribed, progress, last recording), actions (`rescan`, `retranscribe`, `retry_errors`) and the `ha_call_note_transcribed` event.
- Search with several words, a per-person view, stars and memos, and a word list that fixes words the STT engine keeps getting wrong (raw text is kept).
- The optional Claude step also writes a short summary and to-dos, which can go to a `todo` entity.
- Fix any line by hand in the panel (raw text is kept; your edits are never overwritten). The newest recording always goes first, even when it arrives while an older one is half done.
- Word-list candidates from repeated corrections, find and replace inside one recording, loop a line while editing, export a recording as text, and a daily backup of the database (newest 7 kept).
- Pieces the STT engine fails on are marked, shown in the panel, and retried when the queue is empty. Cuts fall on a short breath when no longer pause is near, so words are rarely split.
- File names follow Samsung's defaults (`통화 <name>_YYMMDD_HHMMSS.m4a` for calls, `음성 YYMMDD_HHMMSS.m4a` for voice notes); anything else is listed as "other" with the file time.

Install via HACS as a custom repository (Integration), restart, then add **Call Note** under Settings → Devices & services. Recording and storing calls, and sharing transcripts, is your responsibility — please respect the other party's privacy.

</details>
