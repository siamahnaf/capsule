<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/siamahnaf/assets-kit/main/logo/logo-white.png">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/siamahnaf/assets-kit/main/logo/logo-black.png">
  <img alt="Siam Ahnaf" src="https://raw.githubusercontent.com/siamahnaf/assets-kit/main/logo/logo-black.png" height="auto" width="240">
</picture>

# Capsule

A research notebook in one folder. Run `./capsule`, write Python in the browser, and use every bit of your computer's CPU, memory and GPU. Python, packages, models and caches all stay inside the folder.

## Why

- **One folder, nothing else.** Python, every package you install, downloaded models and all caches live inside the folder. Delete the folder and it's gone.
- **Uses the whole machine.** Your code runs directly on the computer, not in a container. All CPU threads are used, and the GPU is picked up automatically (NVIDIA CUDA or Apple MPS).
- **Spec for AI.** One click copies a description of your computer and how code should run on it. Paste it into an AI assistant and it writes research code that fits your machine.
- **Picks up where it stopped.** The spec asks for code that saves each step's progress to disk, so a long run continues after a crash or restart.
- **Simple to watch.** Every block shows a live timer, a Stop button, and how long it took. A side panel lists all blocks and shows live CPU, memory, GPU and disk use.
- **Normal notebooks.** Work is saved as `.ipynb` files that Jupyter and VS Code also open.

## What you need

- macOS, Windows or Linux
- An internet connection for the first start

Nothing else. Capsule installs its own Python.

## Get started

```sh
git clone https://github.com/siamahnaf/capsule.git
cd capsule
./capsule
```

On Windows, run the same `./capsule` in PowerShell, or `capsule` in Command Prompt.

The first start takes a minute or two: Capsule downloads [uv](https://github.com/astral-sh/uv), installs Python 3.12 and its own packages into the `runtime` folder. After that it starts in a few seconds and opens in your browser.

## Using it

| Area | What it does |
|---|---|
| Code blocks (left) | Write and run Python. Give each block a title. **Shift+Enter** runs a block and moves to the next. |
| Code blocks list (right, top) | Every block with its title and status. Click one to jump to it. |
| Machine (right, bottom) | Live CPU (each core), memory, GPU and disk use, the machine details, and **Spec for AI** with a Copy button. |
| Top bar | Pick or create a notebook, **Run all**, **Interrupt**, **Restart**. |

Install packages from a block:

```python
%pip install torch torchaudio transformers
```

They go into the Capsule folder, not your system.

## Commands

| Command | What it does |
|---|---|
| `./capsule` | Start Capsule and open it in the browser |
| `./capsule --port 9000` | Use another port this time |
| `./capsule --no-browser` | Don't open the browser |
| `./capsule --help` | Help |

Keep the terminal open while you use it. `Ctrl+C` stops Capsule.

## Folders

| Folder | What it holds |
|---|---|
| `workspace/` | Your notebooks. Datasets go in `data/`, results in `outputs/`, saved progress in `checkpoints/`. |
| `runtime/` | Python, packages and every cache. Safe to delete: the next start rebuilds it, but you need to reinstall your packages. |
| `system/` | Capsule itself. |

## Good to know

- Only your own computer can open Capsule. It listens on `127.0.0.1`, and the link in the terminal carries a private key.
- On Windows, keep the folder near the drive root, like `C:\capsule`. Big packages such as PyTorch can hit Windows' path length limit in deep folders.
- Outputs that need JavaScript, such as interactive Plotly charts, aren't shown. Images, tables, text and errors are.

## Uninstall

Stop Capsule and delete the folder. Nothing was installed anywhere else.

## Credits

Capsule uses [uv](https://github.com/astral-sh/uv) by Astral to install Python, [ipykernel](https://github.com/ipython/ipykernel) and [jupyter_client](https://github.com/jupyter/jupyter_client) by Project Jupyter to run code, and [psutil](https://github.com/giampaolo/psutil) to read machine usage.
