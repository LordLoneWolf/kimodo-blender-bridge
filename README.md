<h1 align="center">Kimodo Blender Bridge</h1>

<p align="center"><strong>Generate and direct 3D character motion inside Blender.</strong><br>
Call a local NVIDIA Kimodo installation from text prompts or open Blender curves, then import BVH clips, retarget and bake actions.</p>

<p align="center">
<a href="https://github.com/LordLoneWolf/kimodo-blender-bridge/releases"><img alt="Latest release including prereleases" src="https://img.shields.io/github/v/release/LordLoneWolf/kimodo-blender-bridge?include_prereleases&color=e87942"></a>
<a href="https://github.com/LordLoneWolf/kimodo-blender-bridge/actions/workflows/checks.yml"><img alt="Add-on checks" src="https://github.com/LordLoneWolf/kimodo-blender-bridge/actions/workflows/checks.yml/badge.svg?branch=main"></a>
<a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/LordLoneWolf/kimodo-blender-bridge"></a>
<a href="https://github.com/LordLoneWolf/kimodo-blender-bridge/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/LordLoneWolf/kimodo-blender-bridge?style=flat&color=e87942"></a>
</p>

<p align="center"><strong><a href="https://github.com/LordLoneWolf/kimodo-blender-bridge/releases/tag/v0.5.0-alpha.1">Download 0.5.0 alpha</a></strong> &nbsp; · &nbsp; <a href="#install">Quick start</a> &nbsp; · &nbsp; <a href="#motion-demos">Demos</a> &nbsp; · &nbsp; <a href="#workflow">Workflow</a> &nbsp; · &nbsp; <a href="#research--references">Research</a> &nbsp; · &nbsp; <a href="#roadmap">Roadmap</a> &nbsp; · &nbsp; <a href="https://github.com/LordLoneWolf/kimodo-blender-bridge/discussions">Discussions</a> &nbsp; · &nbsp; <a href="CONTRIBUTING.md">Contribute</a></p>

![Kimodo Blender Bridge — Text prompts, motion paths and pose controls in Blender](kimodo-banner.png)

**Windows · Blender 4.0+ · Local generation** — Independent Blender tools for a separate local [NVIDIA Kimodo](https://github.com/nv-tlabs/kimodo) installation. No model weights, datasets, character rigs or generated clips are bundled.

## Two add-ons, one sidebar

Both scripts install into **3D Viewport → N → Kimodo** and work together:

| Add-on | Version | What it does |
| --- | :---: | --- |
| **Kimodo Bridge** ([download](https://github.com/LordLoneWolf/kimodo-blender-bridge/releases/download/v0.5.0-alpha.1/kimodo_bridge.py)) | `0.5.0` | Prompt-to-motion CLI runner, prompt presets, BVH import & scale presets, rig alignment, Rokoko-style helper-bone retargeting, Mixamo constraint fallback, optional Simple Retarget Tool hook, and action baking |
| **Kimodo Path Director** ([download](https://github.com/LordLoneWolf/kimodo-blender-bridge/releases/download/v0.5.0-alpha.1/kimodo_path_director.py)) | `2.2.0` | Draw or edit an open Poly/Bézier route, fit paths over obstacles, export timed XZ waypoints, set pose/limb targets, and generate along the path |

## Workflow

```mermaid
flowchart LR
  A[Text prompt] --> D[NVIDIA Kimodo CLI]
  B[Open Blender curve] --> C[Path Director targets]
  C --> D
  D -->|TEXT_ENCODER_DEVICE=cpu| E[BVH clip]
  E --> F[Import & scale]
  F --> G[Retarget & bake Action]
```

The bridge automatically sets `TEXT_ENCODER_DEVICE=cpu` so text encoding stays off the GPU (upstream documents `<3 GB` VRAM in this mode instead of `~17 GB`). Generation currently passes `--model kimodo-soma-rp --no-postprocess --bvh --bvh_standard_tpose`.

## Motion demos

### Mixed path and limb constraints

![Raw Kimodo skeleton motion following waypoints F1, F45 and F120 with a right wrist target at F45-47 and left ankle target at F68](examples/mixed-controls-demo.gif)

*Raw local generation preview (`30 fps`, `4 s`) illustrating timed root waypoints (`F1`, `F45`, `F120`) combined with a right wrist target (`F45–47`) and a left ankle target (`F68`).*

### Two-vault comparison across local checkpoints

![Side view comparison of SOMA-RP v1.1, SOMA-RP v1.2 and ARDY Rep v1.2 vaulting over two obstacles before Blender cleanup](examples/model-comparison-demo.gif)

*Offline side-view comparison of three local checkpoints (`SOMA-RP v1.1`, `SOMA-RP v1.2`, and `ARDY Rep v1.2`) on a two-vault constraint test before Blender cleanup. Note: the local experimental checkpoint selector is excluded from `v0.5.0-alpha.1`.*

## Key features

All UI captures below were taken directly in **Blender 5.1.1** using the exact public `kimodo_bridge.py` and `kimodo_path_director.py` scripts with original procedural viewport proxies (no Mixamo or third-party character meshes).

### Kimodo Bridge 0.5.0 — Generation & retargeting

**Prompt generation & BVH import** — Enter custom prompts or use built-in presets (`Simple Walk`, `Combat Dodge`, `Injured Limp`, `Sneak / Crouch`, `Zombie Motion`, `Heavy Carry`), then run `kimodo.scripts.generate` in your isolated conda environment with logs captured in `logs/blender_addon.log`.

![Real Blender 5.1.1 UI with the Kimodo Bridge panel showing prompt presets, Generate From Prompt, Import Settings and a multi-beat BVH clip scrubbing along the Timeline](examples/ui-01-prompt-bvh.gif)

*Locally generated multi-beat `victory_bow.bvh` (`kimodo-soma-rp-v1.1`, 50 diffusion steps, sentence-split prompt) playing in Blender 5.1.1.*

**BVH import & scale presets** — Import the latest generated BVH with quick scale presets (`0.001`, `0.01`, `0.1`, `1.0`) and rescale selected Kimodo armatures.

![Real Blender 5.1.1 UI switching BVH Import Scale presets beside a 1.8 m reference post](examples/ui-02-scale-presets.gif)

*Visual walkthrough of `BVH Import Scale` switching between `1.0`, `0.01` (matched beside a `1.8 m` reference post) and `0.001`.*

**Rokoko-style helper-bone bake** — Recommended for mismatched/Mixamo rigs: builds target-rest helper bones, constrains the target, and bakes visual keyframes.

![Real Blender 5.1.1 Retargeting panel scrolled to Apply Rokoko Style Retarget and Bake Retargeted Action with source, helper and target rigs](examples/ui-03-rokoko-retarget.gif)

*Workflow demonstration showing source BVH skeleton, helper-bone stage and an original blocky target rig inside Blender 5.1.1.*

**Rig transform, alignment & safety helpers** — Inspect and normalize Mixamo-style unapplied rotation/scale inside the current scene, use the lightweight Mixamo constraint fallback or optional [Simple Retarget Tool](https://github.com/cgvirus/Simple-Retarget-Tool-Blender) hook (non-Mixamo rigs), preview bone mapping, align source to target, apply conservative `Very Safe` retarget defaults, clear target animation, and bake actions.

![Real Blender 5.1.1 Retargeting panel showing Check Rig Transforms, Normalize Mixamo Target Transform, Align Source To Target, Preview Bone Mapping and Very Safe Retarget Settings](examples/ui-04-transforms-safety.gif)

*Workflow demonstration showing upright transform normalization and source-to-target alignment alongside the real **Retargeting** controls.*

**Optional demo server controls** — Check or launch a local server on `127.0.0.1:7860` via your own `launch_demo.ps1`.

![Real Blender 5.1.1 Kimodo Demo box showing Offline, Starting and Online status states for 127.0.0.1:7860](examples/ui-05-demo-server.gif)

*UI status-state walkthrough illustrating `Check Kimodo Status` and `Start Kimodo Demo` (`launch_demo.ps1`).*

### Kimodo Path Director 2.2.0 — Curve & constraint authoring

**Draw, edit & fit routes over obstacles** — Author open, single-spline Poly or Bézier curves directly in the viewport, edit handles, and adjust routes over scene obstacles before exporting timed XZ waypoints.

![Real Blender 5.1.1 Motion Path panel drawing an open curve and fitting it cleanly over two barrier blocks](examples/ui-06-path-draw-refit.gif)

*Visual workflow demonstration of drawing an open curve and raising it over two viewport obstacles alongside the real **Motion Path** panel.*

**Preview plan & generate along path** — Refresh the motion plan, inspect timing/heading and pose or limb targets, then run **Generate Along Path** through Kimodo Bridge.

![Real Blender 5.1.1 Motion Path panel paired with a 5.87 m path-guided BVH scrubbing along its Blender curve](examples/ui-07-path-preview-generate.gif)

*Locally generated `5.87 m` path-guided BVH scrubbing along its curve in Blender 5.1.1 with **Motion Path** open.*

## Install

1. Set up [NVIDIA Kimodo](https://github.com/nv-tlabs/kimodo) separately and confirm its command-line generator works with `kimodo-soma-rp`. Follow upstream access, authentication and licensing steps. This adapter expects the CLI layout used with revision `54257dd8ff18aa764d620919427ce4dd29c111d0`.
2. The default root is `E:\AI\Nvidia Kimodo`. For another drive, set the Windows user environment variable `KIMODO_BRIDGE_ROOT` to your trusted absolute installation directory before launching Blender.
3. From [Releases (`v0.5.0-alpha.1`)](https://github.com/LordLoneWolf/kimodo-blender-bridge/releases/tag/v0.5.0-alpha.1), download **`kimodo_bridge.py`** and **`kimodo_path_director.py`**. Keep both filenames unchanged.
4. In Blender Preferences, use **Install from Disk** for each Python file. Enable **Kimodo Bridge** first, then **Kimodo Path Director**. Disable earlier copies before upgrading.
5. In the 3D Viewport, press **N** and select **Kimodo**. Start in a new scene with a short prompt such as *"A person walks forward and stops."* Click **Generate From Prompt**, and inspect the imported motion before retargeting.
6. For path-guided motion, select an open, single-spline Poly or Bézier curve in **Motion Path**, set duration, then click **Generate Along Path**. Check foot contacts and timing before baking.

## Local layout

All paths below are relative to `KIMODO_BRIDGE_ROOT` (default `E:\AI\Nvidia Kimodo`). Use a trusted, writable location.

| Path | Purpose |
| --- | --- |
| `kimodo/` | Upstream NVIDIA Kimodo source checkout (`python -m kimodo.scripts.generate`) |
| `conda_envs/kimodo/python.exe` | Windows Python environment with upstream dependencies |
| `hf_cache/` | Hugging Face cache used by the subprocess |
| `outputs/blender_addon/` | Default generated motion output |
| `logs/` and `tmp/` | Diagnostics (`blender_addon.log`) and temporary files |

Optional integrations (not required for basic CLI generation):
- `launch_demo.ps1` — user-provided launcher for the local Kimodo web demo on port `7860`.
- `third_party/Simple-Retarget-Tool-Blender-main/Simple_Retarget_Tool.py` — optional [Simple Retarget Tool](https://github.com/cgvirus/Simple-Retarget-Tool-Blender) integration.

Back up original character rigs before applying constraints, normalizing transforms or baking actions.

## Research & references

- **NVIDIA Kimodo** — [Project page](https://research.nvidia.com/labs/sil/projects/kimodo/) · [Technical report (PDF)](https://research.nvidia.com/labs/sil/projects/kimodo/assets/kimodo_tech_report.pdf) · [Documentation](https://research.nvidia.com/labs/sil/projects/kimodo/docs/index.html) · [GitHub repository](https://github.com/nv-tlabs/kimodo)
- **Skeleton & benchmark ecosystem** — [SOMA-X](https://github.com/NVlabs/SOMA-X) (`somaskel77`) · [BONES-SEED dataset](https://huggingface.co/datasets/bones-studio/seed)
- **Optional retargeting reference** — [Simple Retarget Tool for Blender](https://github.com/cgvirus/Simple-Retarget-Tool-Blender)

## Alpha status & limitations

- **Verified:** Both modules registered and unregistered in Blender 5.1.1; forward and reverse curve sampling passed on a 4 m test curve; automated syntax and metadata checks run via GitHub Actions.
- **Not yet verified in this release:** Full end-to-end model inference, external retarget tools and rig-specific results for the `v0.5.0-alpha.1` build.
- **Excluded from alpha:** The local experimental checkpoint selector (`v1.1` / `v1.2` / `ARDY Rep`) is intentionally omitted.
- **Feedback wanted:** Foot contact during turns, root-motion behavior, and retargeting fidelity across custom rigs. Include Blender version, backend revision and a redacted excerpt from `logs/blender_addon.log` when filing an issue.

## Roadmap

| Priority | Area | Status | Notes |
| --- | --- | --- | --- |
| Next | **Blender 5.1 end-to-end validation** | Planned | Verify fresh prompt generation, path-guided clips and baked retarget actions on `v0.5.0-alpha.1` |
| Next | **Foot-contact & retarget polish** | Planned | Improve turn stability, root-motion handling and bone-mapping diagnostics |
| Later | **Checkpoint selector support** | Evaluating | Cleanly expose supported upstream SOMA checkpoints once compatibility is verified |
| Later | **AI Asset Studio interop** | Proposed | Pair generated & rigged characters from [ai-asset-studio](https://github.com/LordLoneWolf/ai-asset-studio) directly with Kimodo motion clips |

## Community & contributing

Share motion tests, rig feedback or feature ideas in [GitHub Discussions](https://github.com/LordLoneWolf/kimodo-blender-bridge/discussions), open an [issue](https://github.com/LordLoneWolf/kimodo-blender-bridge/issues), or read [CONTRIBUTING.md](CONTRIBUTING.md) before submitting a pull request.

## Credits and licensing

These Blender scripts are distributed under **GPL-3.0-or-later**. See [LICENSE](LICENSE). They were developed with assistance from OpenAI Codex. **This project is independent of NVIDIA and is not an official NVIDIA release.**

NVIDIA Kimodo code is available separately under Apache-2.0. Model checkpoints (such as `Kimodo-SOMA-RP`), datasets, SOMA assets and optional third-party retargeting tools have their own terms. Review the [upstream licensing information](https://github.com/nv-tlabs/kimodo#license) and applicable model card before use. This repository grants no rights to those external components.
