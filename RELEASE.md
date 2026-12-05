# Windows EXE와 자동 배포 운영

## 현재 배포 상태

최신 준비 버전은 **1.1.1**이며, 면책 안내와 제작자명을 포함한다. 기존 공개 배포 제한은 유지한다. 이 버전은 통상 릴리스의 설치 EXE·서명 매니페스트·구성 요소만 만들며 별도 오프라인 테스트 패키지를 만들지 않는다. 로컬 실행 파일은 `build/frozen/SnowHuntingApp/SnowHuntingApp.exe`다.

개발 소스는 `https://github.com/ysb5715-prog/snow-hunting-desktop` (Private), 배포 저장소는 `https://github.com/ysb5715-prog/snow-hunting-releases` (Public)다. 낚시 프로젝트와 독립된 Git 저장소이며 버전은 `release_config.json`의 `1.0.0`부터 관리한다.

현재 `publication_approved`는 `false`다. Ultralytics Enterprise 라이선스가 없고 구매 계획도 없으므로 바이너리·학습 모델의 공개 배포를 보류한다. 상세 검토는 `LICENSE_REVIEW.md`를 참고한다. Private Actions 아티팩트와 로컬 EXE로 검증할 수 있다.

## 최초 개발 환경

기존 `.venv`, `.venv-gpu`, `Start.bat`, `detect_live.bat`는 계속 사용할 수 있다. EXE 빌드는 Windows x64 Python 3.13.3과 CUDA 11.8용 PyTorch 2.7.1을 사용한다. 패키징 때문에 GPU를 CPU로 바꾸지 않는다. 기존 Detector의 GPU 오류 시 CPU 재시도 동작은 유지한다.

새 PC에서는 다음과 같이 별도 환경을 만든다.

`constraints-release.txt`는 검증 환경의 기본 의존성 48개 버전을 고정한다. 런타임을 바꿀 때 함께 검토하고 갱신한다.

```powershell
py -3.13 -m venv .venv-release
.venv-release\Scripts\python -m pip install -r requirements-release.txt
```

이 작업 PC의 `.venv-release`는 기존 GPU 가상환경의 site-packages를 `.pth`로 참조하고 서명 라이브러리만 별도로 설치한다. 기존 환경을 삭제하면 이 참조 환경도 사용할 수 없으므로 새 PC에서는 위의 독립 설치 방식을 사용한다.

`assets/`에는 실행에 필요한 동굴·포털·팝업 검출 템플릿 세 장과 원본 SB 로고 `icon_2.png`, 7개 크기의 `snow_hunting.ico`를 둔다. 아이콘은 `python make_icon.py`로 재생성한다. 개인 수집 화면, `configs/*.json`, AppData 설정, 데이터셋, 학습 결과 전체와 비밀키는 배포하지 않는다. 배포 모델은 `runs/v2/weights/best.pt` 한 개이며 SHA-256은 `model_source.json`에 고정한다.

## 서명키와 GitHub 설정

최초 한 번 `python release_tools.py keygen`을 실행하면 `.release-secrets/signing.key`와 공개키가 만들어진다. 이미 생성된 키는 덮어쓰지 않는다. 비밀키를 오프라인 백업하고 저장소에 추가하지 않는다. 기존 설치는 빌드 시 포함한 공개키만 신뢰한다. 키 분실 시 새 키로 기존 사용자에게 자동 업데이트할 수 없으며 설치 프로그램을 다시 배포해야 한다.

Private 저장소 Settings → Secrets and variables → Actions에서 다음을 설정한다.

| 이름 | 종류 | 내용 |
| --- | --- | --- |
| `SNOW_SIGNING_KEY` | Secret | signing.key의 Base64 한 줄. CI 빌드 시만 사용하며 EXE에는 넣지 않는다. |
| `SNOW_RELEASE_TOKEN` | Secret | 공개 배포 저장소 한 곳의 Contents: Read and write 권한을 가진 별도 fine-grained PAT. 실제 공개 배포를 시작할 때 발급한다. 개발 저장소 읽기 권한은 필요 없다. |
| `LICENSE_REVIEW_APPROVED` | Variable | 라이선스 해결 및 공개 배포 결정 후에만 문자열 `true`. 현재 미설정 상태를 유지한다. |

개발 저장소에는 모델을 Git으로 커밋하지 않고 Private 릴리스 `model-v2`의 `best.pt`로 보관한다. 워크플로는 해당 저장소의 단기 `GITHUB_TOKEN`으로만 읽는다. 개발 PC의 Git 인증 토큰을 배포 EXE나 일반 설정에 넣지 않는다.

공개 배포를 시작하려면 라이선스 문제를 먼저 해결한 뒤 위 Variable과 `release_config.json`의 `publication_approved`를 모두 바꾼다. 현재 구현에서는 비용 없는 비공개 배포가 가능한 것으로 판정하지 않았다.

### 1.1.1 공개 배포와 친구 설치 절차

현재 Actions 워크플로는 활성 상태다. Public 공개 게시 단계는 라이선스 조건이 해결되지 않아 실행하지 않는다. Secret 값은 저장소·EXE·로그·Public 자산에 넣지 않는다.

제작자가 직접 해야 하는 일은 다음과 같다.

1. 기존 모델을 비공개 소스로 재배포할 권한을 입증하거나, 다른 구현·모델로의 전환 또는 소스 공개 요건 변경을 별도로 결정한다. 라이선스 검토 기록을 갱신한 뒤 공개를 승인한다.
2. Public `ysb5715-prog/snow-hunting-releases`만 선택한 fine-grained PAT에 Contents: Read and write 권한을 주고, Private 개발 저장소의 Actions Secret `SNOW_RELEASE_TOKEN`으로 등록한다. 서명용 `SNOW_SIGNING_KEY`는 이미 등록되어 있으며 공개하지 않는다.
3. 라이선스 해결 후에만 `release_config.json`의 `publication_approved=true`와 Private Actions Variable `LICENSE_REVIEW_APPROVED=true`를 설정한다.
4. 버전·변경사항·모델 해시를 확인하고 Private 저장소에 코드를 커밋한 뒤 같은 버전 태그를 올린다. 예: `git tag v1.1.1`과 `git push origin v1.1.1`. 이미 공개된 태그·자산은 덮어쓰지 않는다.

태그 워크플로는 테스트 → Windows 빌드 → 서명·EXE 실행 검증 → Private 아티팩트 → Public Draft 업로드 → 원격 파일 목록·SHA-256 검증 → 정식 공개 순서다. 부분 업로드나 검증 실패 시 Draft를 정식으로 공개하지 않는다. 현재는 이 공개 단계에 진입하지 않는다.

공개 성공 후에는 Releases 페이지의 `SnowHuntingSetup-1.1.1.exe` 다운로드 링크 한 개만 친구에게 전달한다. 친구는 인터넷 연결 상태에서 설치 EXE를 실행하면 필요한 앱·모델·런타임을 자동으로 받는다. 설치 후 바로가기로 실행하고 발밑·감도를 보정한다. 이후 바로가기로 실행할 때마다 최신 버전을 확인하고 변경된 구성 요소만 받는다. Python을 별도로 설치하거나 Private 저장소 인증 토큰을 입력할 필요가 없다. NVIDIA GPU 사용 시 호환 드라이버가 필요하다.

다음 버전도 `release_config.json`과 `CHANGELOG.md`를 갱신해 새 버전 태그를 올리는 같은 절차를 사용한다. 소스·모델·의존성 변경이 없으면 해당 구성 요소의 내용 해시와 다운로드를 재사용한다. 이 절은 라이선스 해결 후의 운영 절차이며 현재 유효한 공개 설치 링크가 생성되었다는 뜻이 아니다.

## 로컬 빌드 및 확인

```powershell
.venv-release\Scripts\python -B -m unittest discover -s tests
.venv-release\Scripts\python -B build_release.py
.venv-release\Scripts\python -B release_tools.py verify dist\1.1.0
build\frozen\SnowHuntingApp\SnowHuntingApp.exe --smoke-test
build\frozen\Updater.exe --check
dist\1.1.0\SnowHuntingSetup-1.1.0.exe --check
```

동일 버전 출력 폴더가 이미 있으면 빌드 스크립트가 중단된다. 실패 원인을 고친 후 기존 출력 폴더를 보관용 이름으로 옮기거나 새 버전을 사용한다. `--skip-freeze`는 이미 만든 실행 파일로 패키징만 재시도할 때 사용하며, 앱 코드를 바꾼 뒤에는 사용하지 않는다. `--skip-installer`는 구성 요소 패키지 검증용이다.

`--smoke-test`는 앱에서 로딩한 동일한 모델로 빈 이미지 YOLO 추론과 GUI 생성·종료를 수행한다. 모델을 두 번 로딩하지 않는다. 이 모드에서는 잠수 방지 입력도 끈다. 실제 게임 사냥을 검증하는 명령은 아니다.

공개 배포 보류 중에는 설치 EXE가 인터넷에서 구성 요소를 받을 공개 릴리스가 없다. `dist/1.1.0`의 모든 파일을 함께 두고 `dist\1.1.0\SnowHuntingSetup-1.1.0.exe --offline --assets-dir dist\1.1.0`으로 설치하거나, 로컬 `build/frozen/SnowHuntingApp/SnowHuntingApp.exe`를 실행한다. 자동 검사에서는 추가로 `--install-root`와 격리된 AppData를 사용해 실제 사용자 설정을 보호한다.

1.1.0부터 메인·설치·업데이터·고정 진입 EXE에 같은 ICO를 포함한다. 설치 시 바탕화면과 시작 메뉴에 아이콘을 지정한 바로가기를 만든다. 기존 설치의 고정 진입 EXE는 서명된 활성 슬롯의 `control/SnowHunting.exe`를 검증한 뒤 원자적으로 교체한다. 사용 중인 파일이면 다음 실행에서 재시도한다. 1.0.0 업데이터로 받은 첫 실행도 새 앱의 보조 작업에서 같은 검증을 수행한다. 아이콘·공개 신뢰 정보는 작은 app 구성 요소, 고정 진입 EXE는 updater 구성 요소에 포함한다.

업데이트의 실제 프로세스 시작·실패·복구 프로토콜은 `tests/ready_fixture.py`를 PyInstaller로 별도 빌드한 후 `python -m tests.check_update_process <ReadyFixture.exe 경로>`로 검사할 수 있다. 테스트는 임시 서명키와 격리된 설치 폴더를 사용한다. 이 작은 테스트 EXE는 제품이나 공개 배포 파일에 포함하지 않는다.

다음 명령은 입력을 보내지 않고 모델 클래스, CUDA/GPU, 빈 이미지 추론 8회와 64×64 MSS 캡처 결과를 JSON으로 저장한다. 비교는 같은 PC, 같은 모델과 imgsz 960에서 실행한다. 실게임 영상의 성능을 대신하지 않는다.

```powershell
.venv-release\Scripts\python -B launch_beta.py --diagnostics build\source-diagnostics.json
build\frozen\SnowHuntingApp\SnowHuntingApp.exe --diagnostics build\exe-diagnostics.json
```

## 버전 등록과 자동 배포

```powershell
.venv-release\Scripts\python release_tools.py version 1.0.1
# CHANGELOG.md 수정 후 변경 사항을 검토한다.
git add <검토한 파일>
git commit -m "Release 1.0.1"
.venv-release\Scripts\python release_tools.py tag --push
```

태그 도구는 현재 디렉터리가 설원 전용 저장소의 루트인지 확인한다. 부모의 낚시 저장소에는 태그나 Push를 하지 않는다. 정식 태그는 `v1.0.1`처럼 세 숫자만 사용한다. 태그와 설정 버전이 다르면 Actions가 실패한다.

main Push와 PR은 테스트만 수행한다. 정식 태그 또는 Actions의 Run workflow는 테스트 후 빌드와 Private 아티팩트 생성을 수행한다. Actions에는 GPU가 없으므로 CI의 CPU 실행 검사는 의도된 것이다. 빌드에 포함한 PyTorch 자체는 CUDA 11.8 버전이며 실제 GPU 검사는 별도 PC에서 수행한다.

라이선스 게이트가 열려 있는 정식 태그만 공개 배포 작업으로 넘어간다. 업로드는 Draft 릴리스에 수행하며 원격 파일 전체를 다시 받아 SHA-256을 검사한 후에만 공개한다. 실패한 Draft는 사용자 최신 버전으로 보이지 않는다. 이미 공개된 릴리스는 재작성하지 않으며 수정은 새 버전으로 한다.

## 모델 및 런타임 변경

모델 변경은 새 모델을 검수한 뒤 `runs/v2/weights/best.pt`에 배치하고, `model_source.json`의 SHA-256과 모델 원본 태그를 갱신한다. `.github/workflows/release.yml`의 모델 다운로드 태그도 함께 바꾼다. 새 Private 모델 릴리스에 `best.pt`를 올린 뒤 버전을 올려 빌드한다. 원본 모델과 학습 데이터는 보존한다. 모델만 바뀌면 모델 구성 요소만 다운로드한다.

런타임 변경은 `requirements-release.txt`와 `requirements-gpu.txt`를 함께 검토하고 새 가상환경에서 GPU 회귀 검사를 수행한다. `build_release.py`의 CUDA 버전 검사도 새로 검증한 버전과 맞춰야 한다. CUDA DLL은 토치 휠에서 가져오며 NVIDIA 드라이버는 설치 파일에 포함하지 않는다. 사용 PC에는 호환 NVIDIA 드라이버가 필요하다.

## 설치와 업데이트 동작

사용자는 최초 한 번 `SnowHuntingSetup-버전.exe`를 실행한다. 관리자 권한 없이 `%LOCALAPPDATA%\Programs\SnowHunting`에 설치하고 Windows가 알려주는 바탕화면에 바로가기를 만든 뒤 실행한다. 한국어·공백이 있는 사용자 경로를 지원한다. `--install-root 경로`는 별도 테스트 설치용이다.

설치 EXE는 작은 웹 설치 프로그램이다. 최초 설치에는 인터넷이 필요하며 서명된 매니페스트를 확인한 후 구성 요소를 자동 다운로드한다. 오래된 설치 EXE도 최신 정식 버전이 있으면 바로 설치한다. 설치 후에는 인터넷 없이 기존 앱을 실행할 수 있다. 공개 배포가 보류된 현재는 제작자가 `SnowHuntingSetup-1.0.0.exe --assets-dir dist\1.0.0`처럼 로컬의 서명된 패키지 폴더를 지정해 설치를 검증한다. `--assets-dir`도 동일한 서명·해시 검사를 수행하며 검증 우회 옵션이 아니다.

로컬 빌드에서 변경 없는 압축 패키지는 `build/component-cache`의 내용 해시·SHA-256 검증을 거쳐 재사용한다. 캐시가 손상되면 현재 빌드 입력에서 다시 생성한다. `--smoke-test` 설치 검사는 바탕화면 바로가기를 만들지 않는다.

```text
SnowHunting/
  SnowHunting.exe                 고정 바로가기 대상
  active.json                    실행 슬롯과 복구 상태, 원자적 교체
  versions/1.0.0-해시/
    SnowHuntingApp.exe            기존 GUI 앱 (PyInstaller onedir)
    control/Updater.exe           버전별 업데이터 (onefile)
    _internal/                   Python, Torch/CUDA, OpenCV 등
    runs/v2/weights/best.pt       기존 모델
    caved.png, portaled.png, event_popup.png
    licenses/                    의존성 라이선스와 버전 목록
    version.json, version.sig    서명된 설치 파일 목록
```

사용자 설정은 기존 `%LOCALAPPDATA%\SnowHunting`의 `ground_anchor.json`, `tracking.json`, `beta.json`을 그대로 사용한다. DPAPI 웹후크도 같은 Windows 사용자에서 그대로 읽는다. 업데이트는 이 폴더의 설정을 덮어쓰지 않는다. 다른 Windows 계정으로 이동한 DPAPI 암호문은 복호화할 수 없으므로 웹후크를 다시 입력해야 한다. 수집 도구의 `configs/settings.json`은 기존 개발용 위치를 유지하며 EXE에는 포함하지 않는다.

실행 시 최신 정식 릴리스를 조회한다. 같은 버전, 인터넷 끊김, API 제한에는 확인 창 없이 기존 버전을 시작한다. 최신 조회 요청 타임아웃은 3초다. 새 버전만 서명 정보를 추가 조회한다. 다운로드는 작업 스레드, 화면 갱신은 Tk 주 스레드에서 수행한다.

각 구성 요소는 파일 목록의 내용 해시로 판별한다. 앱, 모델, Torch/CUDA, 기타 의존성, 업데이터를 분리하며 GitHub 파일 크기 제한을 피하도록 큰 그룹은 나눈다. 바뀌지 않은 그룹은 로컬 파일 SHA-256을 검사한 뒤 같은 디스크의 하드링크로 재사용한다. 하드링크를 지원하지 않으면 복사한다. 압축 파일과 개별 파일을 모두 검증한 후 새 슬롯을 완성하고 active.json을 한 번 교체한다. 실행 중인 EXE를 덮어쓰지 않는다.

PyInstaller가 DLL을 최상위와 `torch/lib`에 중복 배치한 경우에도 두 경로를 모두 유지한다. 같은 구성 요소의 동일한 내용은 ZIP에 한 번만 넣고 서명된 파일 목록의 `link_to`로 복원한다. 참조는 같은 구성 요소 안의 동일 크기·SHA-256 파일만 허용하며 순환·상위 경로 참조는 거부한다. 별도 다운로드나 원본 DLL 삭제 없이 중복 전송을 줄인다. 설치 EXE 자체도 GitHub 파일별 2 GiB 제한을 확인한다.

GUI와 YOLO 모델·검출 템플릿이 준비됐다는 확인 파일을 받으면 새 슬롯을 정상으로 확정한다. 90초 내 준비되지 않거나 시작에 실패하면 자식을 종료하고 이전 슬롯으로 복구한다. 전원 종료로 확인을 못 받은 경우 다음 실행에서 이전 슬롯을 선택한다. 실패한 슬롯은 새 버전이 나오기 전까지 다시 자동 시도하지 않는다. 준비 확인 이후 장시간 사냥 중 발생하는 문제는 자동 롤백 판정 대상이 아니다.

업데이터·앱은 OS 파일 잠금으로 중복 실행을 막는다. 강제 종료 시 잠금은 자동 해제된다. 다운로드 중 중단된 `stage-*` 폴더는 실행 슬롯에 사용되지 않는다. 다음 실행은 새 작업 폴더에서 다시 시작한다. 오래된 슬롯과 비정상 종료 작업 폴더는 자동 삭제하지 않으며 디스크를 점유할 수 있다. 앱을 완전히 종료하고 active.json의 current·previous 이외 폴더만 정리한다. 현재 구현은 다운로드 이어받기와 바이너리 단위 차분을 제공하지 않는다.

## 장애와 복구

- 빌드 실패: Actions 로그와 로컬 `build-release.log`를 확인한다. PyTorch를 CPU 휠로 바꾸지 않는다. `.release-secrets/signing.key`와 공개키 일치, 모델 SHA-256, 디스크 공간을 확인한다.
- 통신·다운로드·검증 실패: 기존 버전으로 실행한다. `%LOCALAPPDATA%\SnowHunting\updater.log`와 `beta.log`에서 원인을 확인한다. 서명·해시 실패를 우회하지 않는다.
- 원격 업로드 실패: Draft 상태를 유지한다. 권한·파일 제한·통신을 해결한 뒤 같은 워크플로를 재실행한다. 공개 완료한 버전은 수정하지 않는다.
- 앱 시작 실패: 이전 정상 슬롯으로 자동 복구한다. 직접 설치를 복구할 때는 정상 설치 프로그램을 다시 실행한다. 이전 기능으로 전체 사용자 복구가 필요하면 이전 소스를 **더 높은 새 버전**으로 빌드한다. 버전을 낮춰 게시해도 자동 업데이트하지 않는다.
- Python 없는 PC, 새 Windows 사용자, 실제 게임 입력과 GPU별 호환성은 별도 검증이 필요하다. Windows Defender/SmartScreen 표시는 업데이트 서명과 별개다. 이 구현은 Windows Authenticode 코드 서명을 추가하지 않는다.

검증 범위와 실제 결과는 `RELEASE_VALIDATION.md`에 기록한다.
