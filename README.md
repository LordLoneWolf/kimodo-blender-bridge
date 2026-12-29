# Kimodo Blender Bridge

**Independent Blender integration · Windows · Public alpha**

Generate a motion clip from a prompt or guide it along an open curve. The Blender tools call a separate local [NVIDIA Kimodo](https://github.com/nv-tlabs/kimodo) installation. No model, weights, datasets, character rigs or generated clips are bundled.

| Add-on | What it does |
| --- | --- |
| Kimodo Bridge 0.5.0 | Run prompt generation, import BVH motion, retarget and bake an action |
| Kimodo Path Director 2.2.0 | Draw or select a route, adjust timing and heading, place pose or limb targets, and generate along the path |

## Install

1. Set up [Kimodo](https://github.com/nv-tlabs/kimodo) separately and confirm its command-line generator works with the `kimodo-soma-rp` model. Follow upstream access, authentication and licensing steps. This adapter expects the CLI layout used with revision `54257dd8ff18aa764d620919427ce4dd29c111d0`.
2. The default root is `E:\AI\Nvidia Kimodo`. For another drive, set the Windows user environment variable `KIMODO_BRIDGE_ROOT` to your trusted absolute installation directory before launching Blender. See the layout below.
3. From [Releases](https://github.com/LordLoneWolf/kimodo-blender-bridge/releases), download **kimodo_bridge.py** and **kimodo_path_director.py**. Keep both filenames unchanged. In Blender Preferences, use **Install from Disk** for each Python file. Enable Bridge first, then Path Director. Disable earlier copies before upgrading.
4. In the 3D Viewport press **N** and select **Kimodo**. Start in a new scene with a short prompt such as “A person walks forward and stops.” Click **Generate From Prompt**. Check the imported motion before retargeting.
5. For controlled motion, select an open, single-spline Poly or Bézier curve in **Motion Path**. Set the duration, then use **Generate Along Path**. Inspect foot contacts and timing before baking.

## Local layout

All paths below are relative to the root. The source checkout and Python environment must already exist. Use a writable location.

| Path | Purpose |
| --- | --- |
| `kimodo/` | Kimodo source checkout with the Python generation module |
| `conda_envs/kimodo/python.exe` | Windows interpreter with upstream dependencies |
| `hf_cache/` | Hugging Face cache used by the subprocess |
| `outputs/blender_addon/` | Default motion output |
| `logs/` and `tmp/` | Diagnostics and temporary files |

The optional demo launcher expects a user-provided `launch_demo.ps1` and a local server on port 7860. The optional [Simple Retarget Tool](https://github.com/cgvirus/Simple-Retarget-Tool-Blender) integration expects `third_party/Simple-Retarget-Tool-Blender-main/Simple_Retarget_Tool.py`. Neither is required for basic CLI generation. Only use trusted scripts. Keep original rigs backed up before modifying constraints or baking.

## Alpha status

Both modules registered and unregistered in Blender 5.1.1. Forward and reverse sampling passed on a four-metre test curve. Full model inference, external retarget tools and rig-specific results have not been verified with this release. The local experimental checkpoint selector is excluded. Report issues with Blender version, backend revision and a redacted error excerpt.

## Credits and licensing

These Blender scripts are distributed under GPL-3.0-or-later. See [LICENSE](LICENSE). They were developed with assistance from OpenAI Codex. This project is independent of NVIDIA and is not an official NVIDIA release.

NVIDIA Kimodo code is available separately under Apache-2.0. Model checkpoints, data, SOMA assets and optional third-party tools have their own terms. Review the [upstream licensing information](https://github.com/nv-tlabs/kimodo#license) and the applicable model card before use. This release grants no rights to those external components.
