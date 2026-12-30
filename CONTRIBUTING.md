# Contributing

Thanks for helping improve Kimodo Blender Bridge! Both add-ons are independent public alphas for Windows and Blender 4.0+.

## Reporting bugs

Open an [issue](https://github.com/LordLoneWolf/kimodo-blender-bridge/issues) and include:

- Blender version and Windows version
- Upstream NVIDIA Kimodo commit revision (the adapter targets `54257dd8ff18aa764d620919427ce4dd29c111d0`)
- Whether you were using **Kimodo Bridge**, **Path Director**, or both
- A redacted excerpt from `logs/blender_addon.log` (remove personal paths, usernames, or tokens)
- Steps to reproduce (prompt, curve settings, target rig type — e.g., Mixamo, Rigify, custom)

## Local checks (no GPU or Blender required)

Before opening a pull request, run:

```powershell
python -m py_compile kimodo_bridge.py kimodo_path_director.py
```

These same checks run automatically in GitHub Actions on push and pull requests.

## Scope & licensing notes

- Do **not** commit model weights, Hugging Face tokens, generated `.bvh`/`.npz`/`.blend` outputs, Mixamo characters, or third-party add-on source code.
- Contributions to `kimodo_bridge.py` and `kimodo_path_director.py` are licensed under **GPL-3.0-or-later** to match [LICENSE](LICENSE).
- Clearly state in your PR whether you tested interactively in Blender (and which version) or ran syntax-only checks.
