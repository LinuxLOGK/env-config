# Linux 5.4.214 V0 환경 설정 및 기능 검증

개선 전 기준 커널 V0의 공통 설정, 툴체인, 기본 시험 도구와 공개용 검증 로그입니다.
2026-11-18에 새 설정으로 재빌드·설치·실제 부팅·IPv6 멀티캐스트 1그룹 시험을 확인했습니다.
11월 25~26일에는 이 설정으로 1,024그룹을 포함한 v1.1 전체 본측정에 참여했습니다. 아래 기본 시험 기록은 11월 18일 시점입니다.

## 기준과 환경

| 항목 | 검증한 값 |
| --- | --- |
| V0 소스 커밋 | `9f02aa34e179d1b0185a27980dd5bafd0f2e6e59` |
| 커널 버전 / release | `5.4.214` / `5.4.214-team-v0` |
| 실행 빌드 | `#2 SMP Wed Nov 18 00:51:23 KST 2026` |
| 설정 SHA-256 | `73c1bf18579b05d3bd33f4fb54cf09f9a99f16f935609f80677f65e37c1af2d1` |
| 설치 이미지 SHA-256 | `40e6f8b06bce84057c93700109a318bd4e96db6a2d565c56481d8380c281e5a8` |
| 게스트 | Ubuntu 20.04.6 LTS / x86_64 |
| VM 자원 | vCPU 8 / RAM 8192 MiB（게스트 표시 7.8 GiB）/ swap 2 GiB |
| 호스트 CPU | Intel Core i5-13600KF / 물리 코어 14 / 논리 프로세서 20 |
| 툴체인 | GCC 9.4.0 / GNU ld 2.34 / GNU Make 4.2.1 / Python 3.8.10 |
| 가상화 | VirtualBox 7.2.16 / VT-x 직접 사용 / 최신 로그 NEM fallback 0건 |
| 커널 상태 | taint=0 / VBox 모듈 미로드 |
| 기본 시험 | 가입 그룹 5개 수신 / 미가입 그룹 0개 수신 / 정리 확인 |

[고정한 V0 소스 커밋](https://github.com/LinuxLOGK/linux/commit/9f02aa34e179d1b0185a27980dd5bafd0f2e6e59)을 사용합니다.
커널 소스 전체, 설치 이미지·모듈·백업과 개인 호스트 설정 파일은 이 묶음에 포함하지 않습니다.

## 공통 설정과 이번 변경

`common-v5.4.214.config`는 빌드에 사용한 파일과 바이트 단위로 같습니다.
소스 `.config`, 설치 config, 이미지 내장 config와 실행 `/proc/config.gz`를 풀어 얻은 config의 SHA가 모두 위 값과 일치했습니다.
다른 비교 이미지도 같은 설정·VM·툴체인을 사용해야 합니다. 다른 하드웨어에서는 부팅 드라이버를 먼저 검토합니다.

`config-changes.diff`는 이전 공개 공통 설정 대비 `scripts/diffconfig` 결과입니다.

| 항목 | 이전 → 현재 | 이유 |
| --- | --- | --- |
| `CONFIG_IRQ_TIME_ACCOUNTING` | n → y | irq/softirq 시간 측정 지원 |
| `CONFIG_IKCONFIG` | m → y | 커널에 설정 내장 |
| `CONFIG_IKCONFIG_PROC` | n → y | 실행 설정 확인 |
| `CONFIG_DUMMY` | n → y | dummy 장치를 쓰는 fixture의 환경 요구 충족 |
| `CONFIG_VBOXGUEST` | m → n | 측정 커널의 게스트 모듈 제외 |
| `CONFIG_HAVE_SCHED_AVG_IRQ` | 미설정 → y | IRQ_TIME_ACCOUNTING·SMP에 따른 자동 설정 |

`IPV6`, `NAMESPACES`, `NET_NS`, `VETH`는 모두 y입니다. HZ=250과 기존 부팅·NIC 설정은 유지했습니다.
`CONFIG_LOCALVERSION=""`, `LOCALVERSION_AUTO=n`이며 빌드·설치 인자로 `LOCALVERSION=-team-v0`를 사용했습니다.
빌드는 성공했지만 warning 6건(objtool 4건, 프레임 크기 2건)이 있었고 `logs/build.log`에 그대로 보존했습니다.

## 설치·부팅과 외부 게스트 모듈

설치 이미지와 빌드 `bzImage`를 비교했고, initramfs의 AHCI 포함·VBox 모듈 제외와 GRUB 항목을 확인했습니다.
같은 release를 재설치했으므로 문자열 외에도 새 boot ID·실행 빌드 #2·실행 config SHA를 대조했습니다.
기존 커널 설치 파일 보존도 별도로 확인했습니다.

`CONFIG_VBOXGUEST=n`만으로 외부 Guest Additions 모듈 설치·로드까지 막지는 못합니다.
이 VM에는 다음 별도 정책을 적용했습니다. 다른 VM에서는 실제 설치 훅·서비스 구성을 확인해야 합니다.

- `5.4.214-team-v*`에 대해서만 VBox 설치 훅의 외부 모듈 빌드를 건너뜁니다.
- `vboxadd.service`, `vboxadd-service.service`에 `ConditionKernelVersion=!5.4.214-team-v*`를 적용했습니다.
- 측정 release의 외부 `vboxguest`, `vboxvideo`, `vboxsf` 모듈을 격리하고 모듈 의존성·initramfs를 갱신했습니다.
- 새 부팅에서 두 서비스의 `ConditionResult=no`, VBox 모듈 미로드, taint=0을 확인했습니다.

`logs/install.log`의 taint=12288은 **설치 후 재부팅 전의 이전 커널 상태**입니다.
새 부팅 이후의 상태는 `logs/boot.log`와 `logs/test.log`에서 확인합니다.

## 실제 1그룹 시험과 optmem 적용 범위

2026-11-18 새 설정의 V0에서 실행한 결과입니다.

```text
net.core.optmem_max = 262144
sent_joined=5, sent_unjoined=5
received_joined=5, received_unjoined=0
PASS: joined payload received, unjoined payload absent
TAINTED=0
```

가입 그룹은 `ff12::1234`, 미가입 그룹은 `ff12::5678`, UDP 포트는 54021입니다.
시험 후 임시 namespace·veth·수신 프로세스·임시 폴더가 없는지 별도 확인했습니다.
통과 기준은 가입 payload 1개 이상·미가입 0개입니다. 성능·손실률·대규모 가입 결과로 확대하지 않습니다.

**optmem=262144는 시험 당시 부팅에만 적용했습니다.** 이후 재개 부팅에서는 기본값 20480으로 돌아왔고,
V0 #2·config SHA·taint=0·게스트 모듈 차단은 유지됐습니다. 그 재개 부팅에서 1그룹 시험을 다시 실행한 것은 아닙니다.
모든 비교 이미지에서 시험 전 값을 적용하고 실제 측정 namespace에서도 확인·기록해야 합니다.

## 파일 확인과 기본 시험 재실행

저장소 루트에서 다음을 실행합니다. 이 묶음은 `V0/` 폴더에 둡니다.

```bash
cd V0
sha256sum -c SHA256SUMS
sha256sum -c common-v5.4.214.config.sha256
```

아래는 준비된 Linux 게스트에서 사용할 **재실행용 명령**입니다. 공개 자료를 갱신하면서 이번 부팅에 재실행한 명령은 아닙니다.
`iproute2`, Python 3와 sudo 권한이 필요합니다.

```bash
test "$(uname -r)" = "$(cat expected-release.txt)" &&
test "$(cat /proc/sys/kernel/tainted)" = 0 &&
gzip -dc /proc/config.gz | cmp - common-v5.4.214.config &&
sudo sysctl -w net.core.optmem_max=262144 &&
sysctl net.core.optmem_max &&
sudo bash ./ipv6-one-group.sh
```

시험은 독립된 tx/rx namespace를 만들고 종료 시 정리합니다. 이 도구는 `IPV6_JOIN_GROUP`을 사용하며
`IPV6_MULTICAST_ALL=0`을 지정하지 않습니다. W_B의 `MCAST_JOIN_GROUP`·소켓 메모리·다수 그룹 검사 도구와 구분합니다.

## 파일 구성과 공개 처리

| 파일 | 내용 |
| --- | --- |
| `common-v5.4.214.config`, `.sha256` | 실제 검증한 설정과 해시 |
| `config-changes.diff` | 이전 공개 공통 설정 대비 이번 변경 |
| `metadata.json`, `expected-release.txt`, `toolchain.txt` | 소스·빌드·환경·시험 결과 |
| `ipv6-one-group.sh`, `ipv6-one-group.py` | 기본 기능 시험 도구 |
| `logs/build.log`, `logs/install.log` | 새 설정의 빌드·설치 로그 |
| `logs/boot.log` | 최초 새 부팅과 재개 부팅의 구분된 확인 로그 |
| `logs/test.log` | 262144 적용·송수신·독립 정리 확인 |
| `logs/host-virtualization.txt` | 재개 부팅의 최신 VT-x 직접 사용 근거 |
| `SHA256SUMS` | 이 파일을 제외한 모든 공개 파일의 상대경로 체크섬 |

로그는 공개용 사본입니다. 개인 이름·계정·호스트명·개인 절대경로·boot ID·파일시스템 UUID·MAC 주소·개인 커널 식별 정보는 제거/치환했습니다.
커밋·설정·산출물 해시·실제 송수신 수·경고는 유지했습니다. 셸 시험 도구는 이전 대화에 관한 주석 한 줄만 제거했고 실행 부분은 같습니다.
`metadata.json`에 실제 실행한 원본과 공개한 시험 도구의 해시를 구분해 기록했습니다.

측정 VM의 vCPU는 8개로 유지합니다. V0·VL·VI·VIS 모두 같은 VM에서 같은 vCPU 수로 비교합니다.
전체 본측정 중 V0로 10번 부팅해 120회를 수집했습니다. 매회 원본에 기록된 release·설정 SHA-256·부팅 이미지 SHA-256이 계획과 일치했고 taint는 0이었습니다.
