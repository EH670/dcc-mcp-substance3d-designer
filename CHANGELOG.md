# Changelog

## [0.10.0](https://github.com/EH670/dcc-mcp-substance3d-designer/compare/8491f08~1...v0.10.0) (2026-11-30)


### Features

* **lookdev:** add headless Blender 4.5+/5.x Cycles OptiX 8-shot PBR lookdev studio (`render_lookdev`), 18%-grey photometric EV calibration, 1:1 UV scaling, 4x4 ortho top-down, -1.85 EV backlit silhouette, 4-HDRI grazing matrix, and 2x2 Disp-vs-Normal/BaseColor/Raw-Roughness AOV diagnostics ([865fab0](https://github.com/EH670/dcc-mcp-substance3d-designer/commit/865fab0), [970eb22](https://github.com/EH670/dcc-mcp-substance3d-designer/commit/970eb22))
* **skills:** register `render_lookdev` (with `diag_split`, `exposure=0.0`, `top_tile_repeat=4.0`) and `overwrite`/`force` options in `designer-offline` and `designer-session` ([8f5cb26](https://github.com/EH670/dcc-mcp-substance3d-designer/commit/8f5cb26), [15f8fec](https://github.com/EH670/dcc-mcp-substance3d-designer/commit/15f8fec), [82f0bc2](https://github.com/EH670/dcc-mcp-substance3d-designer/commit/82f0bc2))
* **offline:** auto-detect installed Designer CLI, raise 8K 16-bit map limit to 512 MiB, and add `overwrite` option ([8491f08](https://github.com/EH670/dcc-mcp-substance3d-designer/commit/8491f08))


### Bug Fixes

* **lookdev:** fix 100x displacement collapse on cm-unit SD FBX shapes (`WORLD` displacement + applied scale), dark matte shadow-catcher floor, negative-fill flag & calibration sphere isolation, outdoor 6:1 hard-sun grazing azimuth, Blender 4.5 / METAL / CPU / Filmic fallbacks, unlit AOV parity (OIDN off, 16 SPP), honest non-clipping HUDs, case-insensitive map lookup, and strict CLI/MCP validation ([879122c](https://github.com/EH670/dcc-mcp-substance3d-designer/commit/879122c))
* **session:** fix SD 16.x `import_resource` (`CopiedAndLinked`), 8K/`RelativeToParent` resolution budget, and `list_node_modules` fallback ([c2a5a57](https://github.com/EH670/dcc-mcp-substance3d-designer/commit/c2a5a57))

## [0.9.0](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.8.1...v0.9.0) (2026-10-17)


### Features

* add offline material artifacts ([#48](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/48)) ([d1ff88c](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/d1ff88cc75da1b0981668a0393439d46d16c79d1))
* add typed RGBA gradient editing ([c545023](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/c545023c29964f2ae7bf84d29775c9f0e508c05d))
* add typed RGBA gradient editing ([8ebad62](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/8ebad628d93ed43621e566ef12b83f8554f633b2))
* land the native Designer artifact stack ([#49](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/49)-[#52](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/52)) on main ([#53](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/53)) ([1ab9818](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/1ab9818abc0430057cad4a0db41abcbc787eca47))
* support compiled package readback ([#46](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/46)) ([2a1e4b2](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/2a1e4b259064a7239aebeda1e4a1603f977c72cd))


### Bug Fixes

* **ci:** require organization token for release PRs ([974b795](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/974b795a6f3dd2ac433c9d0ea0996ef35974ddc2))
* **install:** emit the Install SOP document schema version in reports and receipts ([38623dd](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/38623dd51721a958b8dc5d2e8957e991908333ac))
* preserve native gradient pin order ([9df13ab](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/9df13ab68e613a47e2af23f455773409a67228cb))


### Documentation

* **readme:** add the generated DCC-MCP host matrix pointer ([0d4e5f5](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/0d4e5f5ca68101cfc9a661c6aaf7f573dd5a2256))
* refresh the generated DCC-MCP host matrix pointer ([4da4c35](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/4da4c35bfec6f03239e26f6819d28f6cecec8ee5))
* refresh the generated DCC-MCP host matrix pointer ([#56](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/56)) ([6c0566c](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/6c0566c9149271ffa72f1703801f8a2c0c5bdb96))

## [0.8.1](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.8.0...v0.8.1) (2026-09-20)


### Documentation

* mark effects and lighting recipes experimental and clean up review leftovers ([0818218](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/08182182143dbe77aad99a37210c7be4513724b6))

## [0.8.0](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.7.0...v0.8.0) (2026-09-19)


### Features

* add Designer effects, lighting, particles, dynamics, animation, and plugin skills ([#39](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/39)) ([373f2b5](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/373f2b54985cd578658b10641882c09f8f62020a))

## [0.7.0](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.6.1...v0.7.0) (2026-09-10)


### Features

* add editable material workflow and Designer showcase ([#30](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/30)) ([3b4c1fc](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/3b4c1fc18e9651f2a796740028f8812eff420904))
* expose native graph view inspection ([#36](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/36)) ([d2af5c2](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/d2af5c221d4b7cb99e361411dc3d2eb45b1384f6))
* support separate PBR maps and embedded resources ([d7e6ee4](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/d7e6ee4a6b5daeaada352fcfd0a87daa9325365b))


### Bug Fixes

* detect embedded Python from Windows SDK DLLs ([62d561d](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/62d561de7c4d04b504bd53befa6f9cfa247208f7))
* handle Designer texture connection semantics ([#32](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/32)) ([5761849](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/5761849c7e31c53c0cd9ced7e7ddc70fc94dfef4))
* keep native map export failures retryable ([#35](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/35)) ([a8b7f95](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/a8b7f9566afd048930e742a7eb9fb82809109ea0))
* support native Designer graph authoring and bounded exports ([749ed8b](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/749ed8b7e4fe19fcf74b2da241eb1e486e9a178d))


### Documentation

* align crate lookdev with reference ([#34](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/34)) ([ae1f88a](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/ae1f88a4d3d3ae87e37d69bce6e2a825c5d25f8e))
* display crate UV gallery and related showcases ([73a5c8a](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/73a5c8a42b043ab48cf9b0750c1cfeea78cde8d5))
* link to the available website gallery ([19a7e8d](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/19a7e8d0e8668725f5c975a8d2a37aa06097cfe9))
* refine crate lookdev and ground contact ([f81044b](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/f81044b311e712883ece3a32733fb63215f091ae))
* showcase crate lookdev with SD rust and scratches ([#33](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/33)) ([ca319d7](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/ca319d7c819c8160a0903f8013022dedfc0d850a))

## [0.6.1](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.6.0...v0.6.1) (2026-08-25)


### Bug Fixes

* bind Linux cleanup to stable process handles ([e685372](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/e685372d5afae2dd5169f5a3501a88d6bcbfaba5))
* bind release marker to skill version ([7d6abf7](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/7d6abf726678b501932afcc6cac404f7592c26b6))
* harden release metadata validation ([778371c](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/778371c5e60b54eacc65819fad71f93f5d8c7930))
* synchronize release metadata ([e501305](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/e501305e8380ceb4df747e54e9a8185a8fdb39a8))

## [0.6.0](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.5.0...v0.6.0) (2026-08-25)


### Features

* add Designer install lifecycle ([2ba733b](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/2ba733b733cc61d3573bc07f638f0e0916561628))
* report Designer color management ([c4a00cf](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/c4a00cf448b9043262289e7d721249283d234230))


### Bug Fixes

* defer Designer startup registration ([51ea9cb](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/51ea9cb7269f44f904a6739b660478bee946c797))
* harden Designer install lifecycle ([b5bc159](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/b5bc159641a178478dc3d57fdebbf70f959418f6))

## [0.5.0](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.4.0...v0.5.0) (2026-07-29)


### Features

* import packed PBR materials ([6a400b7](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/6a400b742e304ab505414a5348921e668a011632))
* support ARM packed PBR maps ([0835310](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/0835310306b9a1f61fb39d79661750cc878597e8))


### Documentation

* align agent workflow and branding ([d801ae5](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/d801ae5cb971e4246ae7ef9048378730f44c3b03))
* document CLI install and updates ([c648078](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/c648078ba245a6f3426a221343c1b4a99804c8df))

## [0.4.0](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.3.0...v0.4.0) (2026-07-26)


### Features

* add Qt5 and Qt6 compatible DCC MCP menu ([#9](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/9)) ([eac0f0d](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/eac0f0d598921c508f0d7039fe02d2869187887c))

## [0.3.0](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.2.0...v0.3.0) (2026-07-16)


### Features

* default adapter instances to dynamic ports ([#6](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/6)) ([ae093b1](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/ae093b1493cdc42ec1c6df549e98ac5f53016832))

## [0.2.0](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.1.1...v0.2.0) (2026-07-14)


### Features

* add Designer procedural material workflow ([#4](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/4)) ([edaf106](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/edaf10650299c43eacfee9b6d021d3373d913150))

## [0.1.1](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/compare/v0.1.0...v0.1.1) (2026-07-13)


### Bug Fixes

* support pyside6 in designer ([#2](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/issues/2)) ([af2b797](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/af2b797f83287b0b692b0cdff784121429ba9c16))

## 0.1.0 (2026-07-13)


### Features

* add Substance 3D Designer MCP adapter ([cde8ba3](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/cde8ba3132fc464713857e790bbb8333815358eb))


### Bug Fixes

* synchronize release version metadata ([389a3b6](https://github.com/dcc-mcp/dcc-mcp-substance3d-designer/commit/389a3b6830d967f6a1f77918b5b968f0a1017187))

## Changelog

All notable changes to this project are documented in this file.
