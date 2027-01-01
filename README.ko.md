# Wildcard Deck

🌐 [English](README.md) · [日本語](README.ja.md) · [简体中文](README.zh-CN.md) · **한국어**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)
![Languages](https://img.shields.io/badge/Languages-EN%20%7C%20JA%20%7C%20ZH%20%7C%20KO-6C757D)

**카테고리:** Wildcard Desktop Manager  
**기능:** 와일드카드 생성·편집·정리·검색·조합 및 ComfyUI / sd-webui 전송

Stable Diffusion 와일드카드를 한곳에서 관리하는 데스크톱 앱입니다.

Wildcard Deck은 늘어나는 `.txt` 와일드카드 파일을 정리·검색·시각화하고, 멀티 이미지 썸네일, 커스텀 태그, 즐겨찾기, LoRA / 베이스 모델 인식, 프롬프트 수식어, 캐릭터 조합기, ComfyUI 원클릭 전송, sd-webui 호환 API 기반 썸네일 생성을 하나의 PySide6 GUI에서 제공합니다.

> 주로 Windows에서 개발하고 테스트했습니다.

## 샘플 이미지

![Wildcard Deck 샘플](docs/images/sample.svg)

*실제 스크린샷이 아닌, 설명용 AI 생성 목업 이미지입니다. 썸네일은 샘플 아트워크로 교체했습니다.*

## 주요 기능

### 라이브러리와 정리

- `.txt` 와일드카드 불러오기·편집·저장
- 폴더별 개수가 표시되는 폴더 트리, 폴더 생성·이름 변경·이동(드래그 앤 드롭 지원)
- Shift+클릭 / 드래그 사각형으로 탐색기 스타일 다중 선택
- 우클릭 이름 변경 및 이름 충돌 시 이동 정책 선택(건너뛰기 / 이름 변경 / 덮어쓰기 시 기존 파일 휴지통 이동)
- `sd-dynamic-prompts` 및 `wildcard-gallery` 라이브러리 가져오기(복사 / 이동)
- 읽기 전용 무결성 검사 리포트(카드-DB 차이, 고아 썸네일, 누락된 사이드카, 없는 즐겨찾기)
- 모든 삭제 작업(카드·폴더·썸네일·백업·임시 파일)을 휴지통 이동으로 통일

### 고급 검색과 필터링

- 검색 연산자: AND(`&` / 공백), OR(`|`), 제외(`-` / `!`), 정확한 구문(`"..."`), 그룹화(`(...)`)
- 필드 필터: `lora:` `name:` `tag:` `folder:` `body:`
- 상태 필터: `has:thumb` `has:lora` `is:fav` `is:natural` `is:tags`
- 정규식 및 단어 단위 일치, 전체 폴더 검색, 검색 기록 저장 및 자동 완성
- 즐겨찾기 필터 및 베이스 모델 필터
- LOST LoRA 카드 감지, 표시 전환, LOST 전용 보기, LoRA 이름 일괄 치환(드라이런 확인 포함)

### 프롬프트 편집·수식어·조합기

- 클릭 가능한 태그 칩(클릭: 복사, 우클릭: 편집 / 복사 / 검색)
- LoRA 태그 색상 구분(`<lora:...>`, `<lyco:...>`) 및 LoRA 포함/제외 복사
- 자연문 프롬프트용 앵글·표정 프리셋 수식어
- 고정 포즈 + 캐릭터 조합기

### 썸네일과 갤러리

- 줌 슬라이더가 포함된 `.webp` 썸네일 그리드
- 카드당 다중 이미지(`.preview.webp`, `.g2.webp`, `.g3.webp`, …), 더블클릭 플립 애니메이션 및 페이지 표시(`2/3`), Ctrl+더블클릭 전체 텍스트 복사
- API 없이 기존 이미지를 썸네일로 지정(`.webp` 자동 리사이즈)
- 덮어쓰기 시 1세대 백업(`_thumb_backup/`) 및 복원
- 누락된 썸네일 백그라운드 일괄 생성(프리셋, 랜덤 와일드카드 조합, 드라이런 미리보기, 세션 내 일시 중단/재개)

### 와일드카드 만들기

- 캐릭터 탭 + 동적 커스텀 탭(“+”로 추가)
- 의상/변형별 프롬프트 관리 및 다이얼로그 내 썸네일 미리보기
- 아직 와일드카드가 없는 LoRA 목록(베이스 모델 필터 지원)

### ComfyUI 연동

- 선택된 카드 또는 조합 프롬프트를 원클릭으로 **ComfyUI 생성 큐에 전송**
- **UI 형식 JSON**과 **`Export (API)` 형식 JSON** 모두 지원(SD1.5 / SDXL / Flux / Anima)
- `Note`, `MarkdownNote`, `Reroute`, `PrimitiveNode`, 음소거/바이패스 노드, 딕셔너리형 `widgets_values` 처리
- 사용 노드만 `/object_info/{class_type}`로 조회·캐시하여 빠른 전송 속도 유지
- 전송 시마다 시드 자동 랜덤화 및 즉각적인 UI 피드백(토스트 알림 + 버튼 상태 표시)
- 노드 제목에 `Positive` 또는 `Wildcard Deck`을 포함해 주입 노드를 명시적으로 지정 가능
- LoRA 텍스트 로더(`ComfyUI-Lora-Manager`의 `LoRA Text Loader` 등)가 있는 워크플로에서 `<lora:...>` 자동 반영(미지원 시 알림에 안내 표시)
- 중첩 서브그래프나 특수 JS 노드를 쓰는 워크플로는 ComfyUI의 **Export (API)** 형식 JSON 사용을 권장

#### 권장 ComfyUI 워크플로

![권장 ComfyUI 워크플로](docs/images/comfyui_recommended_workflow.jpg)

바로 사용할 수 있는 템플릿을 [`docs/workflows/wildcard_deck_comfyui_recommended.json`](docs/workflows/wildcard_deck_comfyui_recommended.json)에 포함했습니다.

- Wildcard Deck에서 전송된 프롬프트의 `<lora:...>` 태그(가중치 생략 `<lora:name>` 포함)를 자동 로드하고, CLIP 인코딩 전에 태그를 제거하며, 시각적 해상도 선택 및 A1111 호환 PNG 메타데이터 저장을 지원합니다.
- 필요한 커스텀 노드: `ComfyUI-Lora-Manager`, `rgthree-comfy`, `ComfyUI-Resolution-Master`.
- 예시로 들어 있는 Anima UNET / CLIP / VAE / Turbo LoRA 파일명은 사용 환경의 모델로 교체하세요(SDXL / Flux는 로더를 교체해 사용).

### sd-webui API 연동

- AUTOMATIC1111, Forge, StabilityMatrix 등 sd-webui 호환 API(`/sdapi/v1/txt2img`) 지원
- 연결 테스트(JSON 응답 검증), 체크포인트 목록 조회, 실시간 API 상태 표시기, ADetailer 지원
- 로컬 생성 서비스 자동 시작/종료 제어(옵션, 본 앱이 시작한 프로세스만 종료)

### LoRA 및 베이스 모델 인식

- `cm-info.json` 및 safetensors 헤더에서 베이스 모델 자동 감지(캐시 지원)
- 카드 배지 — `ill`(Illustrious), `ani`(Anima), `mix` — 및 베이스 모델별 필터링

## 저장 구조

```text
library/
├── wildcards/                        # 와일드카드 파일(.txt)
│   └── Position/
│       ├── character1.txt
│       └── character1.txt.wcm.json   # 커스텀 태그 등 사이드카
└── thumbnails/                       # 썸네일(.webp)
    ├── Position/
    │   ├── character1.preview.webp   # 1번째 이미지
    │   └── character1.g2.webp        # 2번째 이후(.g3, .g4, …)
    └── _thumb_backup/                # 1세대 복원용 백업(.bak)

wildcard_deck.db      # SQLite 인덱스
config.json           # 설정
ui_state.json         # UI 상태(정렬 순서, 분할 위치, 검색 기록 등)
```

커스텀 태그는 각 `.txt` 옆의 `.wcm.json` 파일에 저장되어 와일드카드 파일 자체가 일반 텍스트로 유지됩니다.

## 시작하기

### 요구 사항

- Windows(권장 / 주로 테스트한 환경)
- Python 3.10+
- PySide6, Pillow, requests — `requirements.txt` 참조

### 설치

```bash
git clone https://github.com/rock000914/wildcard-deck.git
cd wildcard-deck
pip install -r requirements.txt
```

### 실행

```bash
python app.py
```

Windows에서는 `run_wildcard_deck.bat`를 더블클릭해 콘솔 창 없이 실행할 수 있습니다.

### 언어

**설정 → 공통 설정 → 표시 언어**에서 日本語 / English / 한국어 / 中文（简体）를 전환할 수 있습니다. 선택 값은 `config.json`의 `ui_language`에 저장되며 재시작 없이 즉시 반영됩니다. 번역 카탈로그는 `wildcard_deck/i18n/<code>.json`에 있으며, 미번역 문자열은 일본어로 표시됩니다.

## 첫 설정

1. **설정 → 공통 설정**에서 다음을 확인/입력하세요:
   - **라이브러리 루트** (기본값: `library/wildcards`)
   - **썸네일 루트** (기본값: `library/thumbnails`)
   - **LoRA 폴더** (베이스 모델 감지 및 LOST 판별에 사용)
   - **API 베이스 URL** (기본값: `http://127.0.0.1:7860`) 및 선택적 자동 시작 명령
   - **ComfyUI URL** (기본값: `http://127.0.0.1:8171`)
   - **ComfyUI 워크플로** (UI 또는 API 형식 JSON 경로)
   - **가져오기 소스 경로** (선택: `sd-dynamic-prompts` / `wildcard-gallery`)
2. **새로고침**을 클릭해 라이브러리를 스캔하세요.

탐색, 검색, 편집, 조합, 기존 이미지를 썸네일로 지정하는 기능은 생성 서비스가 없어도 동작합니다.

## 프로젝트 구조

| 파일 | 역할 |
| --- | --- |
| `app.py` | 진입점 |
| `wildcard_deck/main_window.py` | 메인 창 |
| `wildcard_deck/api.py` | sd-webui 호환 API 클라이언트 |
| `wildcard_deck/comfyui_client.py` | ComfyUI 워크플로 변환 및 큐 클라이언트 |
| `wildcard_deck/generation_service.py` | 로컬 생성 서비스 시작/종료 제어 |
| `wildcard_deck/repository.py` | SQLite 인덱스, 파일시스템 작업 및 휴지통 헬퍼 |
| `wildcard_deck/integrity.py` | 읽기 전용 무결성 및 고아 파일 검사 |
| `wildcard_deck/models.py` | 데이터 모델(`AppSettings`, `WildcardEntry`) |
| `wildcard_deck/config.py` | `config.json` / `ui_state.json` 저장 |
| `wildcard_deck/search_query.py` | 검색 쿼리 파서 및 필터 컴파일러 |
| `wildcard_deck/prompt_modifier.py` | 앵글·표정 프롬프트 수식어 |
| `wildcard_deck/slot_composer.py` | 고정 포즈 캐릭터 조합기 로직 |
| `wildcard_deck/thumbnail_presets.py` | 썸네일 생성 프리셋 |
| `wildcard_deck/thumbnail_generation_dialog.py` | 일괄 썸네일 생성 다이얼로그 |
| `wildcard_deck/random_generation_dialog.py` | 랜덤 생성 다이얼로그 |
| `wildcard_deck/new_wildcard_dialog.py` | 와일드카드 신규 생성 다이얼로그 |
| `wildcard_deck/settings_dialog.py` | 설정 다이얼로그 |
| `wildcard_deck/tag_editor.py` | 태그 칩 편집 위젯 |
| `wildcard_deck/thumbnail_model.py` | 썸네일 목록 모델과 델리게이트 |
| `wildcard_deck/thumbnail_workers.py` | 썸네일 로딩 워커 |
| `wildcard_deck/single_thumbnail_worker.py` | 단일 썸네일 생성 워커 |
| `wildcard_deck/workers.py` | 백그라운드 스캔·일괄 처리 워커 |
| `wildcard_deck/widgets.py` | 공용 위젯 |
| `wildcard_deck/theme.py` | 디자인 시스템 토큰과 위젯 빌더 |
| `wildcard_deck/icons.py` | 2배 해상도 라인 아이콘 |
| `wildcard_deck/i18n.py` | UI 언어 전환 및 카탈로그 로더 |
| `wildcard_deck/i18n/*.json` | 영어 / 한국어 / 중국어 번역 카탈로그 |
| `wildcard_deck/ui_utils.py` | 파일 관리자 헬퍼와 공용 컨텍스트 메뉴 |
| `wildcard_deck/logging_setup.py` | 로테이션 로깅 설정 |
| `docs/workflows/wildcard_deck_comfyui_recommended.json` | 권장 ComfyUI 워크플로 템플릿 |
| `tests/` | 자동 단위 및 오프스크린 GUI 테스트 |

## 테스트 실행

```bash
python -m unittest discover -s tests
```

참고: `tests/test_comfyui_client.py`를 직접 실행하면 `http://127.0.0.1:8171` 실시간 연결 확인이 포함됩니다.

## 변경 이력

업데이트 내역은 [CHANGELOG.md](CHANGELOG.md)를 참고하세요.

## 라이선스

아직 지정되지 않았습니다(TBD).
