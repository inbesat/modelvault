# ModelVault

Saves Hugging Face models to your own private Telegram channel, so you can restore them byte for byte if the original disappears. The model is streamed through memory and never written to your disk while archiving.

## Setup (Windows, Python 3.11 or newer)

In PowerShell, inside this folder:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python modelvault.py setup
.venv\Scripts\python modelvault.py selftest
```

`setup` asks for an `api_id` and `api_hash` from https://my.telegram.org. You can log in with a bot token or with your own account, and it can create the private channel for you when you use your own account. Type these only into your own terminal.

`selftest` sends dummy data up and back and compares it. Run `selftest --mb 2000` once before you archive files over 1.8 GB, because that tests a full-size part.

Below, `python` means `.venv\Scripts\python`.

## Everyday use

| Command | What it does |
|---|---|
| `python modelvault.py web` | Opens a local page with most of the commands below |
| `python modelvault.py archive <link>` | Archives a model. Shows the versions and sizes, then asks |
| `python modelvault.py list` | Shows what is in the vault |
| `python modelvault.py verify <number>` | Downloads everything again and checks every hash |
| `python modelvault.py restore <number> <folder>` | Writes the model to a folder and checks it |
| `python modelvault.py check [number]` | Asks whether the originals are still online |
| `python modelvault.py history <number>` | Shows everything that happened to a model |
| `python modelvault.py repair <number>` | Uploads only missing or changed parts again |
| `python modelvault.py search [words]` | Finds abliterated models and shows the evidence for each label |
| `python modelvault.py mark <link>` | Marks a model as important |
| `python modelvault.py unmark <link>` | Removes the mark |
| `python modelvault.py marks` | Lists the marked models |
| `python modelvault.py export <number> <folder>` | Makes a checked second copy, for example on an external drive |
| `python modelvault.py mirror <number>` | Makes a private second copy on Hugging Face. Shows the size and asks |
| `python modelvault.py copies <number>` | Checks the second copies |
| `python modelvault.py schedule` | Adds a daily `check` to Windows Task Scheduler. Asks first |
| `python modelvault.py import <manifest>` | Adds a model back to the catalogue |
| `python modelvault.py setup` | Connects Telegram |
| `python modelvault.py selftest` | Tests the connection with dummy data |

If a transfer stops, run the same command again. Finished parts are kept.

`mirror` needs a Hugging Face token with write access. Log in with `.venv\Scripts\hf auth login`.

## Recovery

**The original is gone.** Run `restore`. It reads Telegram first. If Telegram can't supply a part, it tries your drive copy, then your private Hugging Face copy, then the original. Every part must match its hash, whichever copy it came from. To choose one yourself, add `--from drive` (or `telegram`, `mirror`, `original`).

**`verify` says a model is damaged.** Run `repair`. It needs one other working copy of the damaged part.

**This computer is lost.** Install ModelVault on the new one and run `setup` with the same Telegram account. When it offers to create a channel, answer `n`, then post the code it shows in your old channel. In that channel, search for `MANIFEST`, download the newest manifest file of each model, and run `import` on each one. After that, `restore` works as before.

**Telegram is lost.** Only second copies can help then. A folder made by `export` holds the ordinary model files, so you can use it without ModelVault. Make one for every model you can't afford to lose.

Your settings and catalogue are in the `.modelvault` folder in your user folder. Deleting it doesn't delete the archive, but you would have to import every manifest again.

## Limits and risks

- **Telegram could delete the channel or restrict the account.** Storing large files there isn't what it was made for, and there is no guarantee. If you log in with your own account, that account carries the risk.
- **It takes time.** The first real test ran at about 0.65 MB/s up and 1 MB/s down. At that speed, 10 GB takes more than 4 hours to archive and nearly 3 hours to verify.
- **It uses data.** Archiving uses twice the model's size: once down, once up. Verifying uses it once more.
- **Files are split into 1.89 GB parts** to stay under Telegram's 2 GB limit.
- **The computer must stay awake and online during a transfer.** You can close the browser when using the web page, but not the terminal window.
- **Hugging Face gives free accounts about 100 GB of private storage.** `mirror` refuses to go over that. It copies the whole repo, not only the version you archived.
- **`check` can't tell deleted from private.** Hugging Face gives the same answer for both.
- **Search labels describe what a repo says about itself.** ModelVault doesn't run or test models.
- **Gated models** need their terms accepted on Hugging Face first. ModelVault doesn't work around that.

## Keeping it private

- Anyone who has the `.modelvault` folder can use your Telegram login. Don't share it, sync it or commit it. The API hash in it is encrypted for your Windows account, but Telegram's session file isn't.
- Keep the channel private.
- The web page only listens on this computer, and its link stops working when you close the terminal window.

## Development

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

The tests use fake versions of Telegram and Hugging Face and never touch the real ones. To see the web page on fake data, run `.venv\Scripts\python tests\demo_web.py`.
