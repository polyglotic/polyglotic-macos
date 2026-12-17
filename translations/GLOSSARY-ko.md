# Our Korean words

Use these reviewed Korean terms consistently throughout the 0.1.12 interface.
See [20 choices for native review](review/review-ko.md).

How the Korean is written:
- Polite 합니다/하세요 in full sentences and explanations; concise verb or
  action noun forms on buttons (e.g. 캡처, 저장, 보기, 초기화, 다시 시작).
- Every Korean language name ends in a vowel syllable (`영어`, `중국어(번체)`),
  so particles after `{language}` / `{languages}` use `를`, `가`, `는`, `로`
  (never `을(를)`, `이(가)`, `은(는)`, `(으)로` — checked by test).
- Natural Korean punctuation and spacing; replace English ` - ` with `: `,
  `, `, or a sentence break where clearer.
- Drawn in Malgun Gothic (`style.SCRIPT_FACES`).
- Product and standard names stay as they are: Polyglotic, Plus, Lite, Anki,
  Windows, Mac, Discord, Zoom, Chrome, HSK, SRT, CSV.

| English | 한국어 | Note |
|---|---|---|
| caption (noun) / subtitle | 자막 | Universal in YouTube, Netflix, Windows/macOS |
| caption (verb, Home button / capture audio) | 캡처 | Action button to capture an app's audio (`{app} 캡처`, `{app} 캡처 중지`); not `자막 만들기` |
| capture (audio) | 캡처 | OBS / Windows / Discord convention |
| caption window | 자막 창 | |
| joined window / Join windows | 합친 창 / 창 합치기 | "Separate windows": 창 나누기 |
| finished caption | 확정 자막 | It won't change (not `완성된 자막`) |
| Instant | 즉시 | Caption timing mode |
| Whole captions | 문장 단위 자막 | Caption timing mode |
| Steady | 안정 | Caption timing mode |
| Calm | 차분 | Caption timing mode (waits for words the model is sure of) |
| Quick preview | 미리 보기 | Caption timing (legacy/Lab reference) |
| Live updates | 실시간 업데이트 | Caption timing / live streaming updates |
| Back to live | 실시간으로 | Button label. Use `최신 자막으로 이동` when explaining the shortcut. |
| transcript | 자막 기록 | One app's finished captions (not `대본`) |
| translation | 번역 | |
| Translate into | 번역 언어 | |
| Original only | 원문만 | |
| Detect | 자동 감지 | |
| spoken language / They speak | 말하는 언어 | |
| not playing (app audio status) | 재생 중 아님 | The app is idle. Use `음소거` for the mute control. |
| mute / muted | 음소거 | Windows 11 / macOS / Discord standard |
| Quiet (colour preset) / Quiet view | 차분함 / 차분한 보기 | Visually understated mode (not `조용한 보기`) |
| source (audio selector / label above caption) | 오디오 소스 / 출처 | The selector chooses input. The label identifies the source of a caption. |
| This PC / This Mac | 이 PC / 이 Mac | |
| Everything the PC/Mac plays | PC에서 재생되는 모든 소리 / Mac에서 재생되는 모든 소리 | System-wide audio capture. |
| Everything else | 나머지 소리 | All PC audio except one app (not `그 밖의 모든 것`) |
| Also caption everything else | 나머지 소리도 자막 표시 | The other audio has its own window. |
| Show my speech here | 여기에 내 목소리 표시 | Enables mic audio for captions in this window. |
| Long lines | 긴 줄 | `줄마다 번역 표시` alternates original and translated rows. `원문과 번역 따로` groups them. |
| speaking pace | 말하기 속도 | Use `분당 {wpm}단어` for a pace with units. |
| preset | 프리셋 | Adobe / OBS / macOS standard |
| Look (caption window or app appearance) | 모양 | In the report dialog, the preview button is `보기`. |
| Appearance (app window) | 모양 | Settings > App > Appearance |
| Word links | 단어 연결 | Never `단어 링크` |
| Readings | 발음 표기 | Ruby/reading lines above captions (pinyin, furigana, Jyutping, respelling; not ambiguous `읽기`) |
| re-speak / Re-speaking | 따라 말하기 / 따라 말하는 중 | The shortcut can type another speaker’s words or their translation. |
| dictation | 음성 입력 | Windows 11 & Korean app standard (never `받아쓰기`) |
| Learning load | 학습 분량 | Active set of tracked words. |
| New words to highlight | 강조할 새 단어 | Likely new words beyond the learner’s level. |
| Repeated words | 자주 듣는 단어 | New words the learner has heard several times. |
| listening allowance | 듣기 한도 | Short form: `한도` |
| plan | 요금제 | `내 요금제`, `요금제 선택` |
| pass (prepaid period) | 이용권 | `1개월 이용권`, `3개월 이용권`, `6개월 이용권`, `12개월 이용권` |
| lookup / look up | 사전 찾기 / 찾아보기 | The Words table action `사전 열기` opens a lookup. |
| deck | 덱 | Anki's Korean word (`덱에 추가`, `덱에 있음`) |
| known (status / button) | 아는 단어 / 아는 단어로 표시 | Status: `아는 단어`; action button: `아는 단어로 표시` (or `아는 단어` where space-limited) |
| ignored | 무시 | Word status |
| category | 분류 | |
| level | 수준 | |
| Lock all | 모두 잠금 | Clicks pass through: `클릭이 아래로 전달됩니다` |
| Hide all | 모두 숨기기 | |
| Pause captions / Resume | 자막 일시 중지 / 다시 시작 | |
| Reset positions | 위치 초기화 | |
| tray | 알림 영역 | Windows taskbar tray |
| hotkeys | 단축키 | |
| invite code | 초대 코드 | |
| Sign in / Sign out | 로그인 / 로그아웃 | Korean standard |
| learning data | 학습 데이터 | |
| Lab | 실험실 | Experimental settings section |
| Home | 홈 | Page |
| Words | 단어 | Page |
| Learning | 학습 | Page |
| Account | 계정 | Page |
| Settings | 설정 | Page |
| Help | 도움말 | Page |
