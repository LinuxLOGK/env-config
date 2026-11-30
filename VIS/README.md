# VIS 측정 커널

VI에 소켓 해시 검색을 추가한 커널. 한 소켓의 가입 그룹이 4개가 되면 소켓 해시 테이블을 할당합니다.

| 항목 | 검증한 값 |
| --- | --- |
| 커널 release | `5.4.214-team-vis` |
| Linux 소스 커밋 | [`fce5df76c6e9cd5d40f19775abbc7a7f9dabc593`](https://github.com/LinuxLOGK/linux/commit/fce5df76c6e9cd5d40f19775abbc7a7f9dabc593) |
| 빌드에 사용한 설정 | [`kernel-v5.4.214.config`](kernel-v5.4.214.config) |
| V0 공통 설정과의 차이 | [`config-vs-v0.diff`](config-vs-v0.diff) |
| 설정 SHA-256 | `cbb769a5cb8aba0df7e908e3fd4362d8e7fd6b197ae5959a99323ef2bc94aee7` |
| 측정에 사용한 커널 이미지 SHA-256 | `0f1a1e805dba2f7bf1eed12efec30829fbbe12f451cd9e3a89e1f5fd6a14eb46` |

v1.1 전체 본측정에서 이 커널로 10번 부팅해 80회를 수집했습니다.
모든 회차에서 release·설정 해시·이미지 해시가 측정 계획과 일치했고 커널 taint는 0이었습니다.
측정 품질 기준을 통과한 회차 수는 [metadata.json](metadata.json)에 기록했습니다.

## 빌드 재현

위 커밋을 체크아웃한 깨끗한 커널 소스 트리에 `kernel-v5.4.214.config`를 `.config`라는 이름으로 복사합니다.
Ubuntu 20.04 x86_64 측정 VM에서 사용한 툴체인은 [toolchain.txt](toolchain.txt)에 있습니다. 소스 트리에서 다음을 실행합니다.

```bash
make olddefconfig LOCALVERSION=-team-vis
make -s kernelrelease LOCALVERSION=-team-vis
make -j6 LOCALVERSION=-team-vis
```

release 출력과 [expected-release.txt](expected-release.txt)를 대조합니다.
공유 파일을 내려받은 뒤에는 이 README가 있는 폴더에서 `sha256sum -c SHA256SUMS`로 검증할 수 있습니다.
