# Wildcard Deck

🌐 [English](README.md) · [日本語](README.ja.md) · [简体中文](README.zh-CN.md) · **한국어**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)
![Status](https://img.shields.io/badge/Version-2.5-orange)

**카테고리:** Wildcard Desktop Manager
**기능:** 와일드카드의 생성·편집·정리·검색

Stable Diffusion 와일드카드를 한곳에서 관리하는 데스크톱 앱입니다.

Wildcard Deck은 늘어나는 `.txt` 와일드카드 파일 컬렉션을 정리하고, 검색하고, 시각적으로 확인할 수 있게 해줍니다 — 썸네일, 커스텀 태그, 즐겨찾기, LoRA 인식, sd-webui API를 통한 썸네일 생성까지, PySide6로 만든 하나의 GUI에서 모두 처리합니다.

> 주로 Windows에서 개발하고 테스트했습니다.

## 샘플 이미지

![Wildcard Deck 샘플](docs/images/sample.svg)

*실제 스크린샷이 아닌, 설명용 AI 생성 목업 이미지입니다. 썸네일은 샘플 아트워크로 교체했습니다.*

## 기능

### 라이브러리와 검색

- `.txt` 와일드카드 파일 불러오기·편집·저장
- 폴더별 개수가 표시되는 폴더 트리로 탐색
- 파일 이름, 파일 내용, 커스텀 태그, LoRA 이름을 가로지르는 검색
- LoRA 태그 포함/제외 복사
- `sd-dynamic-prompts`와 `wildcard-gallery` 라이브러리에서 가져오기(복사/이동)
- 우클릭 메뉴에서 카드 이름 변경
- Shift+클릭 / 드래그 사각형으로 탐색기 스타일 범위 선택
- 폴더 트리에서 폴더 생성·이름 변경·이동(드래그 앤 드롭 지원)

### 썸네일과 갤러리

- 라이브러리 전체의 썸네일 그리드
- StabilityMatrix / Forge 스타일 sd-webui API(`sdapi`)로 썸네일을 생성해 `.webp`로 저장
- 생성 없이 기존 이미지를 썸네일로 지정
- 카드마다 여러 이미지 추가(2번째, 3번째, …)하고 더블클릭 플립 애니메이션으로 넘겨 보기(`2/3` 표시로 위치 확인 가능, Ctrl+더블클릭은 전체 텍스트 복사로 유지)
- 와일드카드 자체는 지우지 않고 썸네일 이미지만 페이지 단위로 우클릭 메뉴에서 삭제(휴지통으로 보내 복원 가능)
- UI를 멈추지 않고 백그라운드 스레드에서 누락된 썸네일 일괄 생성
- 생성 시 랜덤 와일드카드를 조합해 더 다양한 미리보기 제공

### 와일드카드 만들기

- 캐릭터 탭과 동적 커스텀 탭(“+”로 직접 추가)
- 의상/변형별 프롬프트 구성과 관리
- 생성 다이얼로그 안에서 썸네일 미리보기
- 색상으로 구분된 LoRA 태그로 사용 중인 LoRA를 한눈에 확인
- 버튼과 테두리 색상으로 상태를 명확히 보여주는 태그 삭제 모드

### 즐겨찾기와 LoRA / 베이스 모델

- 별표 즐겨찾기와 폴더 트리에서의 즐겨찾기 필터
- `cm-info.json`과 safetensors 헤더에서 LoRA의 베이스 모델 자동 감지
- 카드에 베이스 모델 배지 표시 — `ill`(Illustrious), `ani`(Anima), `mix` — 및 베이스 모델별 필터
- 아직 와일드카드를 만들지 않은 LoRA 목록을 베이스 모델로 필터링

### sd-webui API 연동

- JSON 응답 검증을 포함한 연결 테스트
- 체크포인트 목록 가져오기
- API 상태 표시기의 실시간 생성 상태
- ADetailer 지원

## 저장 구조

```text
library/
├── wildcards/                    # Wildcard files (.txt)
│   └── Position/
│       ├── character1.txt
│       └── character1.txt.wcm.json   # Custom tags (sidecar)
└── thumbnails/                   # Thumbnails (.webp)
    └── Position/
        ├── character1.preview.webp   # 1st image
        └── character1.g2.webp        # 2nd and later images (.g3, .g4, …)

wildcard_deck.db   # SQLite index (for fast browsing of large libraries)
config.json           # Settings
ui_state.json         # UI state (sort order, splitter positions, …)
```

커스텀 태그는 각 `.txt` 옆의 사이드카 `.wcm.json` 파일에 저장되므로, 와일드카드 파일 자체는 일반 텍스트 그대로 이식성을 유지합니다.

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

Windows에서는 콘솔 창 없이 앱을 실행하는 `run_wildcard_deck.bat`를 더블클릭해도 됩니다.

### 언어

**설정 → 일반 → 언어**에서 日本語, English, 한국어, 中文（简体） 중 하나로 전환할 수 있습니다.
선택은 `config.json`의 `ui_language`에 저장되며 재시작 없이 즉시 적용됩니다.
번역은 `wildcard_deck/i18n/<code>.json`(일본어 원문을 키로 하는 대응표)에 있으며,
번역이 없는 문자열은 일본어로 표시됩니다.

## 첫 설정

1. **설정** 탭을 열고 다음을 확인하세요:

   - **라이브러리 루트** — 와일드카드 저장 위치(기본값: `library/wildcards`)
   - **썸네일 루트** — 썸네일 저장 위치(기본값: `library/thumbnails`)
   - **API 베이스 URL** — sd-webui API 엔드포인트(기본값: `http://127.0.0.1:7860`)
   - **가져오기 소스 경로** — 기존 `sd-dynamic-prompts` / `wildcard-gallery` 폴더가 있다면 지정

2. **새로고침**을 클릭해 라이브러리를 스캔하세요.

썸네일 생성에는 실행 중인 sd-webui 호환 API(예: AUTOMATIC1111, Forge, StabilityMatrix)가 필요합니다. 탐색, 검색, 편집, 기존 이미지를 썸네일로 지정하는 기능은 API 없이도 동작합니다.

## 프로젝트 구조

| 파일 | 역할 |
| --- | --- |
| `app.py` | 진입점 |
| `wildcard_deck/main_window.py` | 메인 창 |
| `wildcard_deck/api.py` | sd-webui API 클라이언트 |
| `wildcard_deck/repository.py` | SQLite + 파일시스템 작업 |
| `wildcard_deck/models.py` | 데이터 모델(`AppSettings`, `WildcardEntry`) |
| `wildcard_deck/config.py` | 설정 저장 |
| `wildcard_deck/i18n.py` | UI 언어 전환(위젯 번역, 카탈로그 로딩) |
| `wildcard_deck/i18n/*.json` | 영어 / 한국어 / 중국어 번역 카탈로그 |
| `wildcard_deck/theme.py` | 디자인 시스템 — 색상, 치수, 위젯 빌더(외관의 단일 소스) |
| `wildcard_deck/icons.py` | 2배 해상도로 그리는 라인 아이콘 |
| `wildcard_deck/thumbnail_model.py` | 썸네일 목록 모델과 델리게이트 |
| `wildcard_deck/thumbnail_workers.py` | 썸네일 로딩 워커 |
| `wildcard_deck/single_thumbnail_worker.py` | 단일 썸네일 생성 워커 |
| `wildcard_deck/workers.py` | 백그라운드 워커 |
| `wildcard_deck/widgets.py` | 공용 위젯 |
| `wildcard_deck/tag_editor.py` | 태그 편집 위젯 |
| `wildcard_deck/new_wildcard_dialog.py` | 와일드카드 신규 생성 다이얼로그 |
| `wildcard_deck/settings_dialog.py` | 설정 다이얼로그 |
| `wildcard_deck/ui_utils.py` | 파일 관리자 헬퍼와 공용 컨텍스트 메뉴 |
| `wildcard_deck/logging_setup.py` | 로깅 설정 |

## 로드맵

- 자동 테스트
- 더 큰 라이브러리를 위해 큰 목록 뷰를 `QAbstractTableModel + QTableView`로 마이그레이션
- 와일드카드 일괄 이름 변경
- 여러 API 엔드포인트 동시 모니터링
- 규칙 기반 썸네일 자동 생성
- 다크 / 라이트 테마 토글
- CSV / JSON 내보내기

## 알려진 제한 사항

- GUI는 PySide6 기반입니다. 아주 큰 규모에서 목록 성능이 병목이 되면 테이블 모델 마이그레이션을 계획하고 있습니다.
- 테스트 커버리지가 아직 제한적이라 일부 경로는 자동 테스트로 검증되지 않았습니다.
- Windows가 주 대상입니다. 일부 기능(파일 관리자 열기, 경로 처리 등)은 Windows 지향입니다.

## 변경 이력

각 릴리스의 요약은 [CHANGELOG.md](CHANGELOG.md)를 참조하세요. 상세한 전체 개발 이력(일본어)은 [README.ja.md](README.ja.md)에 보존되어 있습니다.

현재 릴리스: **v2.5 (2026-11-03)** — 전문 에셋 브라우저 디자인 시스템으로 UI 재설계, 프롬프트 태그 복사/검색 동작, 플립 애니메이션이 있는 다중 이미지 썸네일, 기존 이미지를 썸네일로 지정하는 기능을 추가했습니다.

## 라이선스

아직 지정되지 않았습니다(TBD).
