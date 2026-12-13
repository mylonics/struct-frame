# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](http://keepachangelog.com/en/1.0.0/)
and this project adheres to [Semantic Versioning](http://semver.org/spec/v2.0.0.html).

<!-- insertion marker -->
## [v0.12.0](https://github.com/mylonics/struct-frame/releases/tag/v0.12.0) - 2026-12-13

<small>[Compare with v0.11.1](https://github.com/mylonics/struct-frame/compare/v0.11.1...v0.12.0)</small>

### Features

- native schema language, system nodes and link tests (#386) ([d4436a8](https://github.com/mylonics/struct-frame/commit/d4436a8d81c1b02d2fcff33892aeba3c2cb1052a) by Rijesh Augustine).

## [v0.11.1](https://github.com/mylonics/struct-frame/releases/tag/v0.11.1) - 2026-11-13

<small>[Compare with v0.11.0](https://github.com/mylonics/struct-frame/compare/v0.11.0...v0.11.1)</small>

### Features

- **Breaking:** **csharp:** target net10.0 only and drop sourcelink package (#384) ([93cb694](https://github.com/mylonics/struct-frame/commit/93cb69475f088f463624757e607fb348f4e64e63) by Rijesh Augustine).

## [v0.11.0](https://github.com/mylonics/struct-frame/releases/tag/v0.11.0) - 2026-11-12

<small>[Compare with v0.10.10](https://github.com/mylonics/struct-frame/compare/v0.10.10...v0.11.0)</small>

### Features

- **vscode:** bring extension into the repo, share language facts (#382) ([2e39a22](https://github.com/mylonics/struct-frame/commit/2e39a22fb967406d5d5ad35c1e76ade030ef2f10) by Rijesh Augustine).
- **Breaking:** overhaul cli, add api helpers and python package layout (#381) ([3422a12](https://github.com/mylonics/struct-frame/commit/3422a12c026aece97a0ecf34eaa29a7321ca814e) by Rijesh Augustine).

## [v0.10.10](https://github.com/mylonics/struct-frame/releases/tag/v0.10.10) - 2026-11-12

<small>[Compare with v0.10.9](https://github.com/mylonics/struct-frame/compare/v0.10.9...v0.10.10)</small>

### Features

- docs-aware cache, acronym-aware naming and schema diff (#376) ([96163d7](https://github.com/mylonics/struct-frame/commit/96163d7f0a902ca73eb49d4d605a11ba808f15c8) by Rijesh Augustine).

### Bug Fixes

- **Breaking:** harden generator validation and cross-language runtimes (#379) ([4ce7501](https://github.com/mylonics/struct-frame/commit/4ce75019c00506c60d544f1c2bfcde9b2b7dc1fa) by Rijesh Augustine).
- support wire evolution of variants in trimmed oneofs (#377) ([5311dbd](https://github.com/mylonics/struct-frame/commit/5311dbd1b8432cb23caf9f2e297d7bc56b933e5c) by Rijesh Augustine).

## [v0.10.9](https://github.com/mylonics/struct-frame/releases/tag/v0.10.9) - 2026-10-06

<small>[Compare with v0.10.8](https://github.com/mylonics/struct-frame/compare/v0.10.8...v0.10.9)</small>

### Features

- **cpp:** accept std::array and std::span buffers in c++ apis (#373) ([7efa51c](https://github.com/mylonics/struct-frame/commit/7efa51c03f10c33e5e890a06c284018f62d0b5ad) by Rijesh Augustine).

## [v0.10.8](https://github.com/mylonics/struct-frame/releases/tag/v0.10.8) - 2026-09-08

<small>[Compare with v0.10.7](https://github.com/mylonics/struct-frame/compare/v0.10.7...v0.10.8)</small>

### Bug Fixes

- serialize oneofs by discriminator, not first non-null (#370) ([e646a2f](https://github.com/mylonics/struct-frame/commit/e646a2fe352b45cd42150c8b7d91586b6bddc797) by Rijesh Augustine).

## [v0.10.7](https://github.com/mylonics/struct-frame/releases/tag/v0.10.7) - 2026-09-01

<small>[Compare with v0.10.6](https://github.com/mylonics/struct-frame/compare/v0.10.6...v0.10.7)</small>

### Bug Fixes

- **ts:** send websocket data as an arraybuffer-backed view (#368) ([a234f8c](https://github.com/mylonics/struct-frame/commit/a234f8c366721a0399f79b318a48d04e7c877a94) by Rijesh Augustine).

## [v0.10.6](https://github.com/mylonics/struct-frame/releases/tag/v0.10.6) - 2026-08-07

<small>[Compare with v0.10.5](https://github.com/mylonics/struct-frame/compare/v0.10.5...v0.10.6)</small>

### Bug Fixes

- **csharp:** keep obj/bin out of the generated csproj build (#366) ([4de38f6](https://github.com/mylonics/struct-frame/commit/4de38f65e579012b62625b452501195e257cef8f) by Rijesh Augustine).
- **csharp:** resolve compiler warnings in runtime and output (#365) ([f2c0a0e](https://github.com/mylonics/struct-frame/commit/f2c0a0efb0c5b8b3702c66beaec055d9df89a255) by Rijesh Augustine).

## [v0.10.5](https://github.com/mylonics/struct-frame/releases/tag/v0.10.5) - 2026-08-06

<small>[Compare with v0.10.2](https://github.com/mylonics/struct-frame/compare/v0.10.2...v0.10.5)</small>

### Features

- **schema:** add field default values (#360) ([c2298cb](https://github.com/mylonics/struct-frame/commit/c2298cb2a146d49ca1f6fb5f5a0d03c264d907f3) by Rijesh Augustine).

### Bug Fixes

- **sdk:** surface handler errors and clamp variable array sizes (#361) ([871079d](https://github.com/mylonics/struct-frame/commit/871079d2ada73ce20fcccf3aea5f112c24eee2af) by Rijesh Augustine).

## [v0.10.2](https://github.com/mylonics/struct-frame/releases/tag/v0.10.2) - 2026-07-06

<small>[Compare with v0.10.1](https://github.com/mylonics/struct-frame/compare/v0.10.1...v0.10.2)</small>

### Bug Fixes

- **schema:** reject message-level extensions_start with oneofs (#357) ([1265037](https://github.com/mylonics/struct-frame/commit/1265037c98b816385b764e39bd67fb4fb0701fb5) by Rijesh Augustine).
- **framing:** recover wedged readers and harden sdk transports (#356) ([3bb018e](https://github.com/mylonics/struct-frame/commit/3bb018e62294866ee4d51828e8f5aea6f1712f60) by Rijesh Augustine).

## [v0.10.1](https://github.com/mylonics/struct-frame/releases/tag/v0.10.1) - 2026-06-26

<small>[Compare with v0.10.0](https://github.com/mylonics/struct-frame/compare/v0.10.0...v0.10.1)</small>

### Features

- **framing:** add try_next drain loop and has_partial to readers (#354) ([95769d7](https://github.com/mylonics/struct-frame/commit/95769d7cb9a85e1ced46a7f18c4b5e364c60cb01) by Rijesh Augustine).

## [v0.10.0](https://github.com/mylonics/struct-frame/releases/tag/v0.10.0) - 2026-06-20

<small>[Compare with v0.9.9](https://github.com/mylonics/struct-frame/compare/v0.9.9...v0.10.0)</small>

### Features

- **sdk:** add request/response api (#351, #352) ([9fd3c84](https://github.com/mylonics/struct-frame/commit/9fd3c84f3c8172dca77db9924dd93a44a0050a14) by Rijesh Augustine).

## [v0.9.9](https://github.com/mylonics/struct-frame/releases/tag/v0.9.9) - 2026-06-16

<small>[Compare with v0.9.8](https://github.com/mylonics/struct-frame/compare/v0.9.8...v0.9.9)</small>

### Bug Fixes

- **ts:** return typed arrays from numeric array getters (#349) ([b8c124f](https://github.com/mylonics/struct-frame/commit/b8c124f30749bb721b4e85e7a1b78fb7a5514f3c) by Rijesh Augustine).

### Performance Improvements

- cut copies and allocations on encode and receive paths (#347) ([2d8c717](https://github.com/mylonics/struct-frame/commit/2d8c717500a9854cf257c28493650a4bea887e69) by Rijesh Augustine).

## [v0.9.8](https://github.com/mylonics/struct-frame/releases/tag/v0.9.8) - 2026-06-15

<small>[Compare with v0.9.7](https://github.com/mylonics/struct-frame/compare/v0.9.7...v0.9.8)</small>

### Bug Fixes

- **framing:** port reader resync to c/py/rust, build js from ts (#345) ([3b2a918](https://github.com/mylonics/struct-frame/commit/3b2a91850fbe21fd9c378463116699f4ffb580a4) by Rijesh Augustine).

## [v0.9.7](https://github.com/mylonics/struct-frame/releases/tag/v0.9.7) - 2026-06-12

<small>[Compare with v0.9.6](https://github.com/mylonics/struct-frame/compare/v0.9.6...v0.9.7)</small>

### Bug Fixes

- **framing:** resync buffer parsers past garbage and crc failures (#343) ([d77d08f](https://github.com/mylonics/struct-frame/commit/d77d08f725ad9fcb1613ec9014b06868ee2d9f92) by Rijesh Augustine).

## [v0.9.6](https://github.com/mylonics/struct-frame/releases/tag/v0.9.6) - 2026-06-11

<small>[Compare with v0.9.5](https://github.com/mylonics/struct-frame/compare/v0.9.5...v0.9.6)</small>

### Features

- **framing:** attach diagnostics to results, count failed bytes (#340) ([1073dff](https://github.com/mylonics/struct-frame/commit/1073dff012f396db1ddf3eab5ae7cd9a96b32717) by Rijesh Augustine).

## [v0.9.5](https://github.com/mylonics/struct-frame/releases/tag/v0.9.5) - 2026-06-10

<small>[Compare with v0.9.4](https://github.com/mylonics/struct-frame/compare/v0.9.4...v0.9.5)</small>

### Code Refactoring

- **cpp:** make sdk transports fully crtp (#338) ([5bb4e74](https://github.com/mylonics/struct-frame/commit/5bb4e7409ad7b2e231786747684466af7394efc2) by Rijesh Augustine).

## [v0.9.4](https://github.com/mylonics/struct-frame/releases/tag/v0.9.4) - 2026-06-10

<small>[Compare with v0.9.3](https://github.com/mylonics/struct-frame/compare/v0.9.3...v0.9.4)</small>

### Features

- **sdk:** report bytes written from sdk and transport sends (#336) ([6d1fcc0](https://github.com/mylonics/struct-frame/commit/6d1fcc0cc3ad7e0e61fef9e7dd6b0b3e2a8f8d68) by Rijesh Augustine).

## [v0.9.3](https://github.com/mylonics/struct-frame/releases/tag/v0.9.3) - 2026-06-09

<small>[Compare with v0.9.2](https://github.com/mylonics/struct-frame/compare/v0.9.2...v0.9.3)</small>

### Features

- **sdk:** forward complete frames with SendDirect in c++ and c# (#334) ([91e34e0](https://github.com/mylonics/struct-frame/commit/91e34e0fe8b0e691eadf21386233954b4c152ac3) by Rijesh Augustine).

### Bug Fixes

- **cli:** return exit codes and fill api baselines (#332, #333) ([54fde67](https://github.com/mylonics/struct-frame/commit/54fde677b8b805bce6e27062dab876080de56d41) by Rijesh Augustine).

## [v0.9.2](https://github.com/mylonics/struct-frame/releases/tag/v0.9.2) - 2026-06-08

<small>[Compare with v0.9.1](https://github.com/mylonics/struct-frame/compare/v0.9.1...v0.9.2)</small>

### Bug Fixes

- accept max_size up to 65535 and keep 16-bit ids in c++ sdk (#330) ([7d90b94](https://github.com/mylonics/struct-frame/commit/7d90b94291c283f89439b031dc4cc45df76fe76d) by Rijesh Augustine).

## [v0.9.1](https://github.com/mylonics/struct-frame/releases/tag/v0.9.1) - 2026-06-08

<small>[Compare with v0.9.0](https://github.com/mylonics/struct-frame/compare/v0.9.0...v0.9.1)</small>

### Features

- **framing:** add parser diagnostics and frame status (#328) ([e07be98](https://github.com/mylonics/struct-frame/commit/e07be98ceefd11c6d0a9ed751faf0e72da64d7af) by Rijesh Augustine).

### Code Refactoring

- **gen:** share discriminator enum helpers across generators (#327) ([2061dc0](https://github.com/mylonics/struct-frame/commit/2061dc05362ae4c8112fa03400863dbe238ece3a) by Rijesh Augustine).

## [v0.9.0](https://github.com/mylonics/struct-frame/releases/tag/v0.9.0) - 2026-05-29

<small>[Compare with v0.8.5](https://github.com/mylonics/struct-frame/compare/v0.8.5...v0.9.0)</small>

### Features

- **schema:** add trimmed and length-prefixed variable oneofs (#318) ([2cb3fdc](https://github.com/mylonics/struct-frame/commit/2cb3fdc76d58dcba17836edc4e72977766e71d2e) by Rijesh Augustine).

### Bug Fixes

- **rust:** honour --equality; test equality, validate and caching (#324) ([c3faf87](https://github.com/mylonics/struct-frame/commit/c3faf87958d65ad655a10a71004b905e404e2cd1) by Rijesh Augustine).
- **tests:** make python decode checks real; verify golden decode (#323) ([4f94c29](https://github.com/mylonics/struct-frame/commit/4f94c29ca5b8e259f3f7bdf7347da404449c4a17) by Rijesh Augustine).

## [v0.8.5](https://github.com/mylonics/struct-frame/releases/tag/v0.8.5) - 2026-05-13

<small>[Compare with v0.8.4](https://github.com/mylonics/struct-frame/compare/v0.8.4...v0.8.5)</small>

### Performance Improvements

- avoid payload copies on receive in ts, js and c# ([343df00](https://github.com/mylonics/struct-frame/commit/343df009fcbac565d76ff5667d1f2ca18b3304c0) by Rijesh Augustine).

## [v0.8.4](https://github.com/mylonics/struct-frame/releases/tag/v0.8.4) - 2026-05-07

<small>[Compare with v0.8.3](https://github.com/mylonics/struct-frame/compare/v0.8.3...v0.8.4)</small>

### Features

- **schema:** allow fixed magic bytes via option magic_bytes (#314) ([3bca871](https://github.com/mylonics/struct-frame/commit/3bca87183fd892d63c50ae7ef835da5b7dc34c5f) by Rijesh Augustine).

## [v0.8.3](https://github.com/mylonics/struct-frame/releases/tag/v0.8.3) - 2026-05-07

<small>[Compare with v0.8.2](https://github.com/mylonics/struct-frame/compare/v0.8.2...v0.8.3)</small>

### Features

- **schema:** add extension fields for wire evolution (#312) ([0949768](https://github.com/mylonics/struct-frame/commit/0949768c3cb51a753131f940efb55b61aa3d2b81) by Rijesh Augustine).
- **sdk:** add js and rust sdks; test sdk units and dispatch (#309) ([4e9a650](https://github.com/mylonics/struct-frame/commit/4e9a65015a6766d21cafff180c1671bc1d535609) by Rijesh Augustine).
- **cli:** add --no_packed for portable c/c++ output (#307) ([9bcf30d](https://github.com/mylonics/struct-frame/commit/9bcf30ddb96daccd594fa348e41f9e47c9ca8c46) by Rijesh Augustine).
- **gen:** generate round-trip tests and rename .proto to .sf (#306) ([cc5325b](https://github.com/mylonics/struct-frame/commit/cc5325bb631a95c052b67c7cd5491e582bc0f20a) by Rijesh Augustine).

### Bug Fixes

- **gen:** use collision-renamed c# enum names in sf_compile.json (#311) ([dfd236c](https://github.com/mylonics/struct-frame/commit/dfd236c87d501e54b99157987c5a8ff83b3110be) by Rijesh Augustine).

## [v0.8.2](https://github.com/mylonics/struct-frame/releases/tag/v0.8.2) - 2026-05-06

<small>[Compare with v0.8.1](https://github.com/mylonics/struct-frame/compare/v0.8.1...v0.8.2)</small>

### Bug Fixes

- **csharp:** use renamed nested enums in the sdk interface (#304) ([05bcc2c](https://github.com/mylonics/struct-frame/commit/05bcc2cd47242b5d5c63c86daef1215d1b7ae5b8) by Rijesh Augustine).

## [v0.8.1](https://github.com/mylonics/struct-frame/releases/tag/v0.8.1) - 2026-05-06

<small>[Compare with v0.8.0](https://github.com/mylonics/struct-frame/compare/v0.8.0...v0.8.1)</small>

### Bug Fixes

- **csharp:** rename nested enums that collide with properties (#302) ([71f4b3e](https://github.com/mylonics/struct-frame/commit/71f4b3e602e56651ae53130887b5951dadaaf92a) by Rijesh Augustine).

## [v0.8.0](https://github.com/mylonics/struct-frame/releases/tag/v0.8.0) - 2026-05-06

<small>[Compare with v0.7.14](https://github.com/mylonics/struct-frame/compare/v0.7.14...v0.8.0)</small>

### Bug Fixes

- **gen:** match sf_compile.json symbols to the new namespaces (#300) ([5c0afa5](https://github.com/mylonics/struct-frame/commit/5c0afa5de9b451daa66eea821cbc127a5e95369a) by Rijesh Augustine).

## [v0.7.14](https://github.com/mylonics/struct-frame/releases/tag/v0.7.14) - 2026-05-06

<small>[Compare with v0.7.13](https://github.com/mylonics/struct-frame/compare/v0.7.13...v0.7.14)</small>

### Features

- **schema:** support enums nested inside messages (#298) ([88d0db7](https://github.com/mylonics/struct-frame/commit/88d0db7c52d760e0f7640e344d2d89e0e5e694be) by Rijesh Augustine).

## [v0.7.13](https://github.com/mylonics/struct-frame/releases/tag/v0.7.13) - 2026-05-04

<small>[Compare with v0.7.12](https://github.com/mylonics/struct-frame/compare/v0.7.12...v0.7.13)</small>

### Code Refactoring

- **Breaking:** unify namespaces and naming across generated code (#296) ([821a6f4](https://github.com/mylonics/struct-frame/commit/821a6f44eea09d6e0124f6a13e9f6287bf1d4b56) by Rijesh Augustine).

## [v0.7.12](https://github.com/mylonics/struct-frame/releases/tag/v0.7.12) - 2026-05-01

<small>[Compare with v0.7.11](https://github.com/mylonics/struct-frame/compare/v0.7.11...v0.7.12)</small>

### Features

- **gen:** add per-language symbol names to sf_compile.json (#293) ([d24789a](https://github.com/mylonics/struct-frame/commit/d24789a4e4c619728ca497d55989554e783d24af) by Rijesh Augustine).

## [v0.7.11](https://github.com/mylonics/struct-frame/releases/tag/v0.7.11) - 2026-05-01

<small>[Compare with v0.7.10](https://github.com/mylonics/struct-frame/compare/v0.7.10...v0.7.11)</small>

### Features

- **gen:** emit cross-package includes for language servers (#287) ([3933091](https://github.com/mylonics/struct-frame/commit/3933091867acc58c425a9133ca6e53d85f470f59) by Rijesh Augustine).

## [v0.7.10](https://github.com/mylonics/struct-frame/releases/tag/v0.7.10) - 2026-05-01

<small>[Compare with v0.7.9](https://github.com/mylonics/struct-frame/compare/v0.7.9...v0.7.10)</small>

### Features

- **rust:** add rust code generator, runtime and test harness (#285) ([a082177](https://github.com/mylonics/struct-frame/commit/a082177b2311032919b12f284ce7ef7287efb1b3) by Rijesh Augustine).

### Bug Fixes

- **csharp:** prefix discriminator enums with the package name (#279) ([1d5d6fa](https://github.com/mylonics/struct-frame/commit/1d5d6fa3d640dda0d7b11c9e24568750b24fbd31) by Rijesh Augustine).

## [v0.7.9](https://github.com/mylonics/struct-frame/releases/tag/v0.7.9) - 2026-03-11

<small>[Compare with v0.7.8](https://github.com/mylonics/struct-frame/compare/v0.7.8...v0.7.9)</small>

### Features

- **csharp:** make sdk transports opt-in with --csharp_sdk (#277) ([4b850ef](https://github.com/mylonics/struct-frame/commit/4b850ef911c17c4626b72fbabac8a1b59b7b8e4d) by Rijesh Augustine).

## [v0.7.8](https://github.com/mylonics/struct-frame/releases/tag/v0.7.8) - 2026-03-11

<small>[Compare with v0.7.7](https://github.com/mylonics/struct-frame/compare/v0.7.7...v0.7.8)</small>

### Code Refactoring

- **csharp:** reorganize the runtime into Framework folders (#273) ([92e8ca9](https://github.com/mylonics/struct-frame/commit/92e8ca9930ee046e3c4cb544497012ff360ac82d) by Rijesh Augustine).

## [v0.7.7](https://github.com/mylonics/struct-frame/releases/tag/v0.7.7) - 2026-03-10

<small>[Compare with v0.7.6](https://github.com/mylonics/struct-frame/compare/v0.7.6...v0.7.7)</small>

### Features

- **csharp:** add async sends and optional strict send ordering (#269) ([7912136](https://github.com/mylonics/struct-frame/commit/79121363e49b42ace8e058db217cdb250da144ce) by Rijesh Augustine).

## [v0.7.6](https://github.com/mylonics/struct-frame/releases/tag/v0.7.6) - 2026-03-09

<small>[Compare with v0.7.5](https://github.com/mylonics/struct-frame/compare/v0.7.5...v0.7.6)</small>

### Bug Fixes

- **csharp:** avoid stalled serial async i/o on windows (#266) ([57f5bae](https://github.com/mylonics/struct-frame/commit/57f5bae75137788a823f2bcbe20d20bbc0d03460) by Rijesh Augustine).

## [v0.7.5](https://github.com/mylonics/struct-frame/releases/tag/v0.7.5) - 2026-02-05

<small>[Compare with v0.7.4](https://github.com/mylonics/struct-frame/compare/v0.7.4...v0.7.5)</small>

### Bug Fixes

- **csharp:** dedupe payload extraction and fix GetMsgId (#262) ([1be0fa6](https://github.com/mylonics/struct-frame/commit/1be0fa673df277a4250d1ba767c568c9164461fc) by Rijesh Augustine).

## [v0.7.4](https://github.com/mylonics/struct-frame/releases/tag/v0.7.4) - 2026-02-05

<small>[Compare with v0.7.3](https://github.com/mylonics/struct-frame/compare/v0.7.3...v0.7.4)</small>

### Code Refactoring

- improve generator and boilerplate efficiency (#255) ([980c96f](https://github.com/mylonics/struct-frame/commit/980c96fe0b94d8fa9187feffcffdddd889b320ed) by Rijesh Augustine).

## [v0.7.3](https://github.com/mylonics/struct-frame/releases/tag/v0.7.3) - 2026-02-05

<small>[Compare with v0.7.2](https://github.com/mylonics/struct-frame/compare/v0.7.2...v0.7.3)</small>

### Features

- **cpp:** add run_test entry point to generic profiling (#253) ([5bb2df7](https://github.com/mylonics/struct-frame/commit/5bb2df71481ba256fa8e2cc6ccca2f6df3c17a63) by Rijesh Augustine).

## [v0.7.2](https://github.com/mylonics/struct-frame/releases/tag/v0.7.2) - 2026-02-04

<small>[Compare with v0.7.1](https://github.com/mylonics/struct-frame/compare/v0.7.1...v0.7.2)</small>

### Bug Fixes

- **csharp:** read serial data via BaseStream (#249) ([50ab268](https://github.com/mylonics/struct-frame/commit/50ab26884573bde98954d70953266788a4eec07a) by Rijesh Augustine).

## [v0.7.1](https://github.com/mylonics/struct-frame/releases/tag/v0.7.1) - 2026-02-03

<small>[Compare with v0.7.0](https://github.com/mylonics/struct-frame/compare/v0.7.0...v0.7.1)</small>

### Features

- **cpp:** add profiling and verification tests (#242) ([1548556](https://github.com/mylonics/struct-frame/commit/1548556d5f4bafb75c9682ff537ba2d805de2e1c) by Rijesh Augustine).

## [v0.7.0](https://github.com/mylonics/struct-frame/releases/tag/v0.7.0) - 2026-02-02

<small>[Compare with v0.6.3](https://github.com/mylonics/struct-frame/compare/v0.6.3...v0.7.0)</small>

### Features

- add envelope messages (#229) ([8259250](https://github.com/mylonics/struct-frame/commit/8259250e8a5048c2af7e7d1f5a29a7ac4d145057) by Rijesh Augustine).
- **cli:** skip regeneration when inputs are unchanged (#228) ([dde7e8f](https://github.com/mylonics/struct-frame/commit/dde7e8fac61b3caa57fcc1e68f5e91af3ecfcb6a) by Rijesh Augustine).

### Code Refactoring

- drop enum-to-string helpers where natively supported (#224) ([3675d30](https://github.com/mylonics/struct-frame/commit/3675d3078b04ca9d83b725d9b207a839273b55b8) by Rijesh Augustine).

## [v0.6.3](https://github.com/mylonics/struct-frame/releases/tag/v0.6.3) - 2026-01-20

<small>[Compare with v0.6.2](https://github.com/mylonics/struct-frame/compare/v0.6.2...v0.6.3)</small>

### Features

- add enum-to-string conversion (#220) ([8e7fb7d](https://github.com/mylonics/struct-frame/commit/8e7fb7d518ee43c18d1fc94b6deba1b4a8f21d2b) by Rijesh Augustine).

## [v0.6.2](https://github.com/mylonics/struct-frame/releases/tag/v0.6.2) - 2026-01-15

<small>[Compare with v0.6.1](https://github.com/mylonics/struct-frame/compare/v0.6.1...v0.6.2)</small>

### Bug Fixes

- **csharp:** make sdk profile parameter nullable ([2362fc3](https://github.com/mylonics/struct-frame/commit/2362fc3c0d37c08ce9eb10ed5842f56f63150f6a) by Rijesh Augustine).

## [v0.6.1](https://github.com/mylonics/struct-frame/releases/tag/v0.6.1) - 2026-01-15

<small>[Compare with v0.6.0](https://github.com/mylonics/struct-frame/compare/v0.6.0...v0.6.1)</small>

### Bug Fixes

- **csharp:** enable nullable annotations and fix warnings ([1b9c9b1](https://github.com/mylonics/struct-frame/commit/1b9c9b131f0215691d1023377cbc203fd59450f4) by Rijesh Augustine).

## [v0.6.0](https://github.com/mylonics/struct-frame/releases/tag/v0.6.0) - 2026-01-15

<small>[Compare with v0.5.0](https://github.com/mylonics/struct-frame/compare/v0.5.0...v0.6.0)</small>

### Features

- **csharp:** add message registry, dispatch and csproj output (#212) ([a65aa27](https://github.com/mylonics/struct-frame/commit/a65aa27d327f18f6fa9cefc6dc330f6b755a2122) by Rijesh Augustine).

## [v0.5.0](https://github.com/mylonics/struct-frame/releases/tag/v0.5.0) - 2026-01-15

<small>[Compare with v0.4.0](https://github.com/mylonics/struct-frame/compare/v0.4.0...v0.5.0)</small>

### Features

- **Breaking:** standardise serialize/deserialize api across languages (#206) ([a212e73](https://github.com/mylonics/struct-frame/commit/a212e73603d13d359df36a0f20e66523c2ad4d3c) by Rijesh Augustine).

### Bug Fixes

- **cli:** copy asio only for c++ with --sdk (#208) ([4e65485](https://github.com/mylonics/struct-frame/commit/4e6548592ccc15fb04bc2a4032e5882ed4b78daa) by Rijesh Augustine).

## [v0.4.0](https://github.com/mylonics/struct-frame/releases/tag/v0.4.0) - 2026-01-14

<small>[Compare with v0.3.1](https://github.com/mylonics/struct-frame/compare/v0.3.1...v0.4.0)</small>

### Bug Fixes

- **framing:** encode variable messages at their packed size ([0578bbf](https://github.com/mylonics/struct-frame/commit/0578bbf7049e38015f374b9bb1ba6c908a879251) by Rijesh Augustine).

## [v0.3.1](https://github.com/mylonics/struct-frame/releases/tag/v0.3.1) - 2026-01-14

<small>[Compare with v0.3.0](https://github.com/mylonics/struct-frame/compare/v0.3.0...v0.3.1)</small>

### Other changes

- ci: check out submodules when publishing (#200) ([9a6a686](https://github.com/mylonics/struct-frame/commit/9a6a6866d90f00eb36827fb3cd533cd4d45d7fa1) by Rijesh Augustine).

## [v0.3.0](https://github.com/mylonics/struct-frame/releases/tag/v0.3.0) - 2026-01-14

<small>[Compare with v0.2.0](https://github.com/mylonics/struct-frame/compare/v0.2.0...v0.3.0)</small>

### Features

- support arrays with more than 255 elements (#194) ([3e42cf9](https://github.com/mylonics/struct-frame/commit/3e42cf963a93722fe3386c7fe57918d59834da2c) by Rijesh Augustine).
- add variable length message encoding (#192) ([d74e3b9](https://github.com/mylonics/struct-frame/commit/d74e3b9923b61456507c4774f02222a3448c31b9) by Rijesh Augustine).

### Code Refactoring

- **csharp:** pack nested structs in place with PackTo ([f49cda4](https://github.com/mylonics/struct-frame/commit/f49cda429c9591427fbe9fabd573b7a185c34a31) by Rijesh Augustine).
- **sdk:** add msg id and magic accessors to ts/js MessageBase ([7dc51cb](https://github.com/mylonics/struct-frame/commit/7dc51cbeefddd888adf251bad944f3f8e37a4a4f) by Rijesh Augustine).
- **cpp:** pass magic bytes as MessageBase template parameters ([b75e9ea](https://github.com/mylonics/struct-frame/commit/b75e9ea843dd4298c0e99e5192f86eccbd855dd2) by Rijesh Augustine).

## [v0.2.0](https://github.com/mylonics/struct-frame/releases/tag/v0.2.0) - 2026-01-13

<small>[Compare with v0.1.4](https://github.com/mylonics/struct-frame/compare/v0.1.4...v0.2.0)</small>

### Features

- **Breaking:** seed fletcher-16 checksum with per-message magic numbers (#187) ([646891e](https://github.com/mylonics/struct-frame/commit/646891ed26fc205c968928b3c80300c833ab6bd0) by Rijesh Augustine).
- **Breaking:** drop underscores from ts/js class names, use camelCase (#185) ([3d4cde3](https://github.com/mylonics/struct-frame/commit/3d4cde34bc9705bde06c3df5d185f529cb33940f) by Rijesh Augustine).
- **Breaking:** unify naming conventions across languages (#183) ([575716b](https://github.com/mylonics/struct-frame/commit/575716bd76b59c780d28f820c7815f7102f5e78b) by Rijesh Augustine).

## [v0.1.4](https://github.com/mylonics/struct-frame/releases/tag/v0.1.4) - 2026-01-12

<small>[Compare with v0.1.3](https://github.com/mylonics/struct-frame/compare/v0.1.3...v0.1.4)</small>

### Bug Fixes

- **sdk:** drop "automatically generated" boilerplate headers (#174) ([680be2d](https://github.com/mylonics/struct-frame/commit/680be2db1738655ee3cb1bfd41c385b5e66dd679) by Rijesh Augustine).

### Code Refactoring

- **Breaking:** remove the frame format generator ([b591d54](https://github.com/mylonics/struct-frame/commit/b591d543e7f415a66d6fdd1d4594e1f1341090a0) by Rijesh Augustine).

## [v0.1.3](https://github.com/mylonics/struct-frame/releases/tag/v0.1.3) - 2026-01-09

<small>[Compare with v0.1.2](https://github.com/mylonics/struct-frame/compare/v0.1.2...v0.1.3)</small>

### Code Refactoring

- **ts:** type BufferWriter.write on MessageBase ([18279e7](https://github.com/mylonics/struct-frame/commit/18279e7b7f80b228e9cb469e148e8c0bd52b9036) by Rijesh Augustine).

## [v0.1.2](https://github.com/mylonics/struct-frame/releases/tag/v0.1.2) - 2026-01-09

<small>[Compare with v0.1.1](https://github.com/mylonics/struct-frame/compare/v0.1.1...v0.1.2)</small>

### Code Refactoring

- **sdk:** generate class-based ts/js messages (#165) ([44fd5e1](https://github.com/mylonics/struct-frame/commit/44fd5e12d36fdfa4df0bffb7e1d1cafda905d003) by Rijesh Augustine).

## [v0.1.1](https://github.com/mylonics/struct-frame/releases/tag/v0.1.1) - 2026-01-09

<small>[Compare with v0.1.0](https://github.com/mylonics/struct-frame/compare/v0.1.0...v0.1.1)</small>

### Features

- **sdk:** let ts/js BufferWriter.write take a message instance ([302f37a](https://github.com/mylonics/struct-frame/commit/302f37a813c10ab779635aa226e7efdbe703065e) by Rijesh Augustine).

### Code Refactoring

- **js:** consolidate javascript framing boilerplate ([d1af7fd](https://github.com/mylonics/struct-frame/commit/d1af7fd4085935990cb664f2e640f1602089f494) by Rijesh Augustine).
- **ts:** consolidate typescript framing boilerplate ([b7e0e9c](https://github.com/mylonics/struct-frame/commit/b7e0e9cfaf03a0c9b61ba3cf413a72592d14a4bc) by Rijesh Augustine).

## [v0.1.0](https://github.com/mylonics/struct-frame/releases/tag/v0.1.0) - 2026-01-09

<small>[Compare with v0.0.57](https://github.com/mylonics/struct-frame/compare/v0.0.57...v0.1.0)</small>

### Features

- **sdk:** add buffer reader/writer and accumulating reader (#155) ([10ddf8c](https://github.com/mylonics/struct-frame/commit/10ddf8c03e656589680537914887f4ee0670f0a0) by Rijesh Augustine).

### Bug Fixes

- **sdk:** support union messages in ts, js and c# tests (#152) ([cf92e04](https://github.com/mylonics/struct-frame/commit/cf92e0476f87ac7f3cb71f87bae3f79040e84965) by Rijesh Augustine).

## [v0.0.57](https://github.com/mylonics/struct-frame/releases/tag/v0.0.57) - 2026-01-08

<small>[Compare with v0.0.56](https://github.com/mylonics/struct-frame/compare/v0.0.56...v0.0.57)</small>

### Features

- **cpp:** add BufferReader, BufferWriter and AccumulatingReader ([b14e7ac](https://github.com/mylonics/struct-frame/commit/b14e7acc5d06912b7c9525111933fca23859eae0) by Rijesh Augustine).

### Code Refactoring

- **cpp:** consolidate cpp framing boilerplate ([152bb2a](https://github.com/mylonics/struct-frame/commit/152bb2a8d76254bf848798853bed5a6f76545150) by Rijesh Augustine).

## [v0.0.56](https://github.com/mylonics/struct-frame/releases/tag/v0.0.56) - 2026-01-07

<small>[Compare with v0.0.55](https://github.com/mylonics/struct-frame/compare/v0.0.55...v0.0.56)</small>

### Features

- add oneof/union support with auto discriminator (#147) ([01ab5b7](https://github.com/mylonics/struct-frame/commit/01ab5b7ab7396b141745dd1743077cb35cf1109c) by Rijesh Augustine).

## [v0.0.55](https://github.com/mylonics/struct-frame/releases/tag/v0.0.55) - 2026-01-07

<small>[Compare with v0.0.54](https://github.com/mylonics/struct-frame/compare/v0.0.54...v0.0.55)</small>

### Code Refactoring

- **cpp:** encode messages via MessageBase id and size ([2d650d2](https://github.com/mylonics/struct-frame/commit/2d650d2abb7c60bd7c949af5ba898995c9f14136) by Rijesh Augustine).

## [v0.0.54](https://github.com/mylonics/struct-frame/releases/tag/v0.0.54) - 2026-01-07

<small>[Compare with v0.0.53](https://github.com/mylonics/struct-frame/compare/v0.0.53...v0.0.54)</small>

### Features

- **Breaking:** enforce msg id limits and use 16-bit combined ids (#141) ([4ab7e5e](https://github.com/mylonics/struct-frame/commit/4ab7e5e0781be0a039bd38a0bbe0fe19a943b5f4) by Rijesh Augustine).

### Code Refactoring

- **cpp:** require explicit MaxObservers in sdk observable ([ee90b16](https://github.com/mylonics/struct-frame/commit/ee90b16d0391b82669fd32d168529a8993657a77) by Rijesh Augustine).

## [v0.0.53](https://github.com/mylonics/struct-frame/releases/tag/v0.0.53) - 2026-01-06

<small>[Compare with v0.0.52](https://github.com/mylonics/struct-frame/compare/v0.0.52...v0.0.53)</small>

### Features

- **framing:** add profile-specific framers and parsers (#136) ([978f00e](https://github.com/mylonics/struct-frame/commit/978f00eb634af2d59913a72176d431ffbddb4f35) by Rijesh Augustine).

## [v0.0.52](https://github.com/mylonics/struct-frame/releases/tag/v0.0.52) - 2026-01-06

<small>[Compare with v0.0.51](https://github.com/mylonics/struct-frame/compare/v0.0.51...v0.0.52)</small>

### Other changes

- ci: add publish and release-to-main workflows ([6369ffd](https://github.com/mylonics/struct-frame/commit/6369ffd249b4924b3fa4adef22988e61f1b35016) by Rijesh Augustine).

## [v0.0.51](https://github.com/mylonics/struct-frame/releases/tag/v0.0.51) - 2026-01-06

<small>[Compare with first commit](https://github.com/mylonics/struct-frame/compare/471d19c274873905ff1082925a10be22425aab58...v0.0.51)</small>

### Features

- **framing:** add minimal frame helpers, docs and examples (#123) ([313bd9b](https://github.com/mylonics/struct-frame/commit/313bd9b7377752e6a1224956a8685a2788140fb5) by Rijesh Augustine).
- **csharp:** generate typed SDK send interface for messages (#122) ([25df500](https://github.com/mylonics/struct-frame/commit/25df500500d1ff08618801bad9fdac13a225015d) by Rijesh Augustine).
- **cpp:** add buffer parsing API and parser feature matrix (#118) ([b7df6d1](https://github.com/mylonics/struct-frame/commit/b7df6d167c03e8694bbc6b1e8627473ee9bdea1b) by Rijesh Augustine).
- **wireshark:** add Wireshark dissector for struct-frame (#119) ([6a493ac](https://github.com/mylonics/struct-frame/commit/6a493ac7f224762cc7c25344110ffff8cd285161) by Rijesh Augustine).
- **framing:** add polyglot parser for multi-frame-type streams (#103) ([43ffab9](https://github.com/mylonics/struct-frame/commit/43ffab9808047d5405cf43de870088767a3c14e6) by Rijesh Augustine).
- **framing:** add frame profile aliases and restructure docs (#101) ([daba5f2](https://github.com/mylonics/struct-frame/commit/daba5f279b6d84d7daed75b0aff5fa9e56dea29a) by Rijesh Augustine).
- **sdk:** add high-level SDK with transport abstraction (#95) ([fc7ef90](https://github.com/mylonics/struct-frame/commit/fc7ef900da089380c754bf29c0610db95b011396) by Rijesh Augustine).
- **schema:** inherit package IDs and resolve cross-package types (#93) ([83be4ae](https://github.com/mylonics/struct-frame/commit/83be4ae946daff143948b8562ea49dce0b6a49ef) by Rijesh Augustine).
- **schema:** add package IDs for 16-bit message IDs and imports (#89) ([1cf4cc5](https://github.com/mylonics/struct-frame/commit/1cf4cc55ac40db630ca996cd53b1a277c5ab4693) by Rijesh Augustine).
- **csharp:** add C# code generator and frame parsers (#73) ([57842b5](https://github.com/mylonics/struct-frame/commit/57842b5e76522632b19f5e296570a9833f54cb07) by Rijesh Augustine).
- **framing:** add boilerplate generator, ship frame_formats.proto (#61) ([dc6fb0f](https://github.com/mylonics/struct-frame/commit/dc6fb0fea1a10fdbb0dcef50b04c3ac561f15f79) by Rijesh Augustine).
- **framing:** generate frame parsers from proto definitions (#56) ([576a12e](https://github.com/mylonics/struct-frame/commit/576a12e63cfee468e668ce2254228c2961f00199) by Rijesh Augustine).
- **framing:** add BasicFrame and BasicFrameWithLen for C and C++ (#52) ([3086998](https://github.com/mylonics/struct-frame/commit/3086998f3aa9a15b516c7d7732ac316ed1d37fe3) by Rijesh Augustine).
- **framing:** add frame format definitions proto file (#48) ([0a747f3](https://github.com/mylonics/struct-frame/commit/0a747f3a0f0d7285ae698f9b2875f6c0aec4aad6) by Rijesh Augustine).
- **js:** add javascript as a language target (#38) ([d9794c4](https://github.com/mylonics/struct-frame/commit/d9794c47ae6388ddfa5c9d649bfde0ffbbef15f7) by Rijesh Augustine).
- **ts:** remove typed-struct dependency (#33) ([5bdf319](https://github.com/mylonics/struct-frame/commit/5bdf319a02a2036d1c923ae0a36f00f513e16f09) by Rijesh Augustine).
- **cpp:** add c++ generator and cross-platform pipe tests (#6, #8) ([e65fe84](https://github.com/mylonics/struct-frame/commit/e65fe846affff511a39c64a102f32eb87fde6438) by Rijesh Augustine).
- **gen:** add experimental array and string support ([28f42d7](https://github.com/mylonics/struct-frame/commit/28f42d791d4f41d1afd772fefa4ba0c8ae3c5e0c) by Rijesh Augustine).
- **gen:** add flatten field option ([f8a164f](https://github.com/mylonics/struct-frame/commit/f8a164f15a76af4e0e17a41c29a339168041cd23) by Rijesh Augustine).
- **graphql:** add graphql schema generator ([d2b2f96](https://github.com/mylonics/struct-frame/commit/d2b2f9668e04f85906669de801a0aa0b47c2df6a) by Rijesh Augustine).
- **py:** add to_dict() to generated python messages ([7221db6](https://github.com/mylonics/struct-frame/commit/7221db6be4c5bb0448468f69e2bfe59044f0be31) by Rijesh Augustine).
- **py:** add __str__ to generated python messages ([d6f54e3](https://github.com/mylonics/struct-frame/commit/d6f54e3383f9792c4a46db9412b3cbe181830cc8) by Rijesh Augustine).
- **py:** add python generator and frame parser ([31dff46](https://github.com/mylonics/struct-frame/commit/31dff46c93b8515134c67d9b3d6a5090c0543961) by Rijesh Augustine).
- **cpp:** add StructFrameDevice c++ wrapper ([91dc515](https://github.com/mylonics/struct-frame/commit/91dc5158bbedd1f23a727707d573692e8db4ee94) by Rijesh Augustine).
- **gen:** add --build_c/--build_ts flags and 64-bit integers ([6b5c859](https://github.com/mylonics/struct-frame/commit/6b5c859134c0cfa5ee0d937fd3dc580748c3c57c) by Rijesh Augustine).
- **gen:** replace nanopb generator with proto-schema-parser ([cfa26f6](https://github.com/mylonics/struct-frame/commit/cfa26f6b2325b53396af04187cc92219edaf1eee) by Rijesh Augustine).
- initial protoc-based code generator for c and typescript ([471d19c](https://github.com/mylonics/struct-frame/commit/471d19c274873905ff1082925a10be22425aab58) by Rijesh Augustine).

### Bug Fixes

- fix multi-message serialization across all languages (#125) ([75b03d8](https://github.com/mylonics/struct-frame/commit/75b03d88cbbab5ab16228186fc47725cf0d2cd9e) by Rijesh Augustine).
- **framing:** fix Bulk, Network and IPC profiles and enable tests (#120) ([373833b](https://github.com/mylonics/struct-frame/commit/373833b452fee96a8197cdf038fe8f6143e2f3f1) by Rijesh Augustine).
- **gen:** fix C++ and TS frame parser output and add C++ format tests ([bb87dde](https://github.com/mylonics/struct-frame/commit/bb87dde5f2ae963cecf4cbea7b0457f4732c7e31) by Rijesh Augustine).
- **cpp:** fix struct packing and checksum calculation (#37) ([fc5e20b](https://github.com/mylonics/struct-frame/commit/fc5e20bf4f7422adc5f2f88557e46d2bbc2190ae) by Rijesh Augustine).
- **tests:** run typescript tests from the compiled output dir (#28) ([e6d3c2e](https://github.com/mylonics/struct-frame/commit/e6d3c2edefe3497d1cc336c5b18a0bc1b8e0dd79) by Rijesh Augustine).
- **build:** stop force-including boilerplate in the wheel ([8b6e531](https://github.com/mylonics/struct-frame/commit/8b6e5319402127e22c9580beedde05d1dcb40756) by Rijesh Augustine).
- **ts:** fix typescript generation and tests (#20) ([a91a74e](https://github.com/mylonics/struct-frame/commit/a91a74e11efd327d55383657d725ac0e4cf20757) by Rijesh Augustine).
- **py:** fix python arrays and cross-compatibility tests (#10) ([8a5a77d](https://github.com/mylonics/struct-frame/commit/8a5a77d3e8f965e43b37c82f094ff2c497980ee4) by Rijesh Augustine).
- **gen:** only print validation details with --debug ([9f1f494](https://github.com/mylonics/struct-frame/commit/9f1f494af1d585fb53197a4f1691c2a4129a11f3) by Rijesh Augustine).
- **build:** force-include boilerplate in sdist and wheel ([b2f5896](https://github.com/mylonics/struct-frame/commit/b2f589673a8686df7feb3075d9da920b8ccf9f68) by Rijesh Augustine).

### Code Refactoring

- **py:** remove deprecated parser options and legacy wording (#131) ([d244e82](https://github.com/mylonics/struct-frame/commit/d244e822fab674db27b0b8957c8c93a2d88d1687) by Rijesh Augustine).
- **framing:** compose frame formats from generic parts (#116) ([319b824](https://github.com/mylonics/struct-frame/commit/319b8241bb96b8a5f5015d9a3def7306fbd886a1) by Rijesh Augustine).
- remove legacy compatibility layers (#112, #114) ([32208c4](https://github.com/mylonics/struct-frame/commit/32208c478f1c1b995a7b4aedce8f00ef1e6cc6ac) by Rijesh Augustine).
- **framing:** split frame parsers into header and payload (#109) ([1c980e8](https://github.com/mylonics/struct-frame/commit/1c980e85e9adbd98928c36f134fb62f5e87f337d) by Rijesh Augustine).
- **py:** rebuild Python framing as header and payload modules ([19f9198](https://github.com/mylonics/struct-frame/commit/19f91989678e21f65563a757f9fdcc7af5d728ec) by Rijesh Augustine).
- **tests:** flatten test runner package into runner.py ([2e05d22](https://github.com/mylonics/struct-frame/commit/2e05d221d3e26e2df71ae34b19982ce5c6ee6354) by Rijesh Augustine).
- **framing:** add GenericFrameParser base classes (#71) ([d108c49](https://github.com/mylonics/struct-frame/commit/d108c494015932fb70657ea860d4a0868ab040f1) by Rijesh Augustine).
- **framing:** share payload parsing across frame types (#69) ([6e7843d](https://github.com/mylonics/struct-frame/commit/6e7843d8c2b2ea475d0dcf33a7a05a4679f50fb7) by Rijesh Augustine).
- **Breaking:** **framing:** restructure frames as header + payload type (#67) ([31fa8ec](https://github.com/mylonics/struct-frame/commit/31fa8ec756c785e3d98b900dd61ed1eb0c8317ad) by Rijesh Augustine).
- **framing:** split boilerplate into a file per frame format (#65) ([2ab8679](https://github.com/mylonics/struct-frame/commit/2ab86792fcda0fc0f3ef70ad29befe259457ea54) by Rijesh Augustine).
- **framing:** drop unused boilerplate for frame_parsers_gen (#63) ([c805782](https://github.com/mylonics/struct-frame/commit/c805782c2d90a11360c4fc081b03f8367ab6cf5a) by Rijesh Augustine).
- **ts:** share field generation logic with js generator (#40) ([4800a46](https://github.com/mylonics/struct-frame/commit/4800a46ca230c944c50961b9268e3115bd3e780f) by Rijesh Augustine).
- **tests:** restructure test runner into config-driven modules ([77f561d](https://github.com/mylonics/struct-frame/commit/77f561d7b0a8a49f7b82147100a3af1802356562) by Rijesh Augustine).
- **py:** replace structured-classes with the struct module (#16) ([736f124](https://github.com/mylonics/struct-frame/commit/736f1248a5ff55ca60a2491acec9df1daac00250) by Rijesh Augustine).
- reorganize repository layout (#2) ([144285a](https://github.com/mylonics/struct-frame/commit/144285a2d0122e504b9d289c11abfc64a1132fed) by Rijesh Augustine).
- **c:** rework parsing around pluggable packet formats ([6fe0c51](https://github.com/mylonics/struct-frame/commit/6fe0c51160500787587c5fb989b26ddb5780feb6) by Rijesh Augustine).
- **c:** rework framing boilerplate and clean up ts output ([010177b](https://github.com/mylonics/struct-frame/commit/010177bbbcfea76c4fdf28e15c80c57d16e40ca8) by Rijesh Augustine).
