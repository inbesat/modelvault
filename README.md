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

`setup` asks for an `api_id` and `api_hash` from https://my.telegram.org. You can log in with a bot token or with your own account. With your own account, setup offers the private channel ModelVault already uses, and only creates a new one if you answer `y`. Type these only into your own terminal.

`selftest` sends dummy data up and back and compares it. Run `selftest --mb 2000` once before you archive files over 1.8 GB, because that tests a full-size part.

To answer the questions in the browser instead of the terminal, run `setup --web`. That page is served by ModelVault on your own PC, and what you type goes from there straight to Telegram. It is for your own Telegram account. To use a bot, run plain `setup`.

Below, `python` means `.venv\Scripts\python`.

## The website and its Connect button

The website is the `web` folder, so any static host can serve it. On Vercel, import the repo and set **Root Directory** to `web`, with no build command. No model files, Telegram details or lists of models are sent to it: the page talks straight to ModelVault on the PC it is open on.

The site's **Download ModelVault for Windows** button installs everything on a PC and connects it: see the Windows setup file below. If you installed ModelVault as above instead, do this once on each PC, after `setup`, with the address of your website:

```powershell
.venv\Scripts\python modelvault.py connect https://name.vercel.app
```

Then open the website there and click **Connect to PC**. The first time, say yes when the browser asks to open ModelVault, when ModelVault asks to allow the website, and if the browser asks to reach apps on this device. After that, paste a link and choose **Store**.

**Find models** searches the public Hugging Face catalogue from the browser, even before connecting to the PC. Filter by format, task and licence, or hide gated repositories and repositories already saved on this PC. The latter two filters apply to each page of results. **Compare** puts up to three repositories side by side using their current Hub listings and metadata. **Store** opens the file choices. The estimate includes the extra download when you select verification.

**Your vault** counts archives and distinct repositories separately. Archive size includes stored and verified archives, excluding damaged and unfinished ones. Select a count to filter the list, or combine a collection with a format and search terms. Search uses cached metadata and file names. Open an archive to filter files by path or checksum and expand an individual hash. Tensor types appear when the Hub supplied Safetensors counts. Older entries may lack that metadata. The menu on the left narrows it to verified, damaged, unfinished, public or important ones, or those whose original is gone or changed. The box above the list searches by model or file name. A model's page shows its parameters, architecture and context length as Hugging Face gave them, its saved model card, its checks, the checksum of every file, and what changed if you stored it more than once. Whatever is running stays in sight at the bottom of the page.

**Managing the queue.** On the Transfers page, **Pause upload** holds the queue after stopping the active upload. **Carry on** resumes that same archive, including any requested verification. Completed parts are kept and an unfinished part starts again. **Pause after this one** lets the current job finish. **Run next** prioritizes a waiting transfer and its follow-up check. These new controls require an updated helper.

**Connection help.** The website checks for the Windows helper for up to 90 seconds. If it answers but the browser needs approval, check the Windows permission window. If it cannot be reached, check the browser's local device permissions and whether the Windows app opened. Choose **Stop waiting** to cancel a connection attempt. A missing Telegram login has its own setup prompt. If the PC didn't confirm an action, reconnect and check Transfers before trying again.

**Transfers** lists what is running, waiting and finished. You can start several things: they run one after another, because they share one Telegram login. The list survives closing the page or restarting the PC. What was waiting then stays on hold until you click **Carry on**, and a stopped or interrupted transfer continues from its finished parts with **Resume** (also shown in the bottom bar) or **Try again**.

**Health** lists the models that need attention and the button that helps. **Quick scan** asks Telegram whether every part is still there and downloads nothing. Only **Verify** checks what is inside the parts. **This PC** shows the version and the Telegram connection, and tests the connections.

**Desktop layout.** `python modelvault.py web --desktop` opens a private page on 127.0.0.1 with the same commands in a dedicated layout: **Local Vault** (overview, collections, category links, search and sorting), **Find Models** (live Hub search with filters, bookmarks and side-by-side comparison of up to three repositories), **Transfers** (queue, hold/Carry on, Pause upload, Run next, Stop and Retry, per-job terminal output), **Archive Health** (needs-help and at-risk models with their remedy buttons, checks for all models) and **This PC & Setup** (runtime status, connection tests, storage group, Telegram and GitHub setup, recovery kit). Category links in the sidebar open the vault already filtered, and uncategorised models wait in **Not sorted yet** for confirmation. Every page offers system, light and dark themes; the choice is remembered in this browser. The design system is described in [`docs/design-system/README.md`](docs/design-system/README.md), with the feature support matrix in [`docs/UI_FEATURE_SUPPORT_MATRIX.md`](docs/UI_FEATURE_SUPPORT_MATRIX.md).

- The website can store, continue, verify, sync, scan, list, search and change a model's category. It can't delete, replace or repair anything in your channel.
- **Make it public** and **Take it down** on a model's page are described below. ModelVault asks on the PC each time.
- **Sync** adds models that another PC stored to this PC's list. It only reads the channel. With a storage group it also takes over changed categories and updates the list in its General topic. Models that are still uploading appear after they finish.
- **Download** saves a stored model to `ModelVault` in this PC's Downloads folder and checks every file. ModelVault asks on the PC each time and shows the size, the free space and the folder. The website can't choose the folder or replace files that are already there. To use another folder, open the local page or run `restore`.
- ModelVault runs in the background with no window. It closes when you click **Disconnect**, or after 15 minutes without use. It never closes during a transfer.
- You can close the page during a transfer, but the PC has to stay on and awake.
- It works on Windows, not on phones. To undo it, run `connect --remove`.

**A second PC with the same Telegram account:** install ModelVault there and run `setup`, `selftest` and `connect`. In `setup`, use the same `api_id` and `api_hash`, log in with the same phone number, and press Enter when it offers the existing channel. Never copy the `.modelvault` folder: Telegram can cancel a login that is used in two places. Each PC keeps its own list, so click **Sync** or run `sync` to add models stored from the other one. Keep both PCs on the same version: 1.1.0 and older can't read models stored by a newer one.

## Categories and the storage group

Every model has a category: Chat, Coding, Vision, Image and video, Audio, Embeddings or Other. **Uncensored** is a label on top, so an uncensored coding model shows up under both. ModelVault suggests one from the model's name and what Hugging Face says. You can change it before storing, or later on the model's page. If it can't tell, it asks. For models you stored earlier, open **Not sorted yet** in the vault, check the suggestions and save them.

**The storage group** is a private Telegram group with a topic for each category, because Telegram channels can't have topics. On **This PC**, click **Create storage group**, or run `group`. ModelVault makes the group and its topics, and gives you an invite link for your own Telegram accounts. The link works for 5 people and for 7 days. Anyone in the group can see and download every model, so only send it to people you trust.

- New models go to the topic of their category. Uncensored ones go to the Uncensored topic.
- Your channel and everything in it stay as they are, and those models keep working.
- Only ModelVault's account can post in the storage topics. Everyone in the group can write in Discussion.
- General has a short message for each model: its category, size and links to its files. This is also how a changed category reaches your other PC. ModelVault only believes messages its own account sent.
- Changing a category later doesn't move the files. They stay in the topic they were first stored in.

**On the download site**, visitors see the category and the Uncensored label, and can pick a category. A model is published with the category you chose. If you change it later, ModelVault changes the public list too, on a PC where publishing is set up. **Sync** does this as well, so models that were public before get their category without uploading anything again.
- **Don't delete a topic in Telegram. That deletes every model in it.**
- Another PC with the same Telegram account finds the group by itself. Update ModelVault there first: 1.5.0 and older don't look in the group, so they can't see models stored in it.
- This needs your own account, because a bot can't make a group.

**Going back to an older version:** 1.4.0 changes how the list on this PC is saved, so 1.3.0 can't open it afterwards. ModelVault keeps a copy from before the change in `.modelvault\backups`. Models in the channel aren't affected.

## The Windows setup file

`ModelVault-Setup.exe` installs all of this on a 64-bit Windows 10 or 11 PC with no Python, terminal or administrator. It sets up the Connect button for one website and then opens the Telegram setup page. Opening a newer setup file updates ModelVault and keeps the Telegram login and the list of models.

The website downloads it from this repo's latest GitHub release, so publish a new one there after building. To build it, with the address of your website:

```powershell
winget install JRSoftware.InnoSetup
.venv\Scripts\python installer\build.py https://name.vercel.app
```

The file ends up in `dist`. It isn't signed, so Windows may show "Windows protected your PC". **More info**, then **Run anyway** continues.

- It installs to `%LOCALAPPDATA%\Programs\ModelVault`. The Start menu gets **ModelVault**, which is the local page, and **ModelVault Telegram setup**.
- It never closes a running ModelVault, because that could cut off a transfer. It asks you to disconnect first.
- Uninstall it in Windows Settings. The Telegram login and list of models stay in `.modelvault` in your user folder.
- The setup file contains no API details, and it can be used by anyone who gets it, with their own Telegram account.

## Everyday use

| Command | What it does |
|---|---|
| `python modelvault.py web` | Opens a local page with most of the commands below. `--desktop` opens the private desktop layout (Transfers, Archive Health, This PC & Setup and the vault views) |
| `python modelvault.py connect <website>` | Lets your website use ModelVault on this PC. `--remove` undoes it |
| `python modelvault.py open` | Used by the Connect button. You don't need to run it |
| `python modelvault.py archive <link>` | Archives a model. Shows the versions and sizes, then asks |
| `python modelvault.py list` | Shows what is in the vault |
| `python modelvault.py verify <number>` | Downloads everything again and checks every hash |
| `python modelvault.py restore <number> <folder>` | Writes the model to a folder and checks it |
| `python modelvault.py check [number]` | Asks whether the originals are still online |
| `python modelvault.py scan [number]` | Checks that every part is still in the channel at the right size. Takes seconds, downloads nothing |
| `python modelvault.py health` | Lists what needs attention: damage, models never verified, originals that are gone |
| `python modelvault.py versions <number>` | Shows every archive of the same model |
| `python modelvault.py compare <number> <number>` | Shows what changed between two archives of a model |
| `python modelvault.py enrich [number]` | Saves the model card and details of models stored earlier |
| `python modelvault.py kit <folder>` | Saves a recovery kit: the lists needed to find every archive again |
| `python modelvault.py doctor` | Tests the catalogue, Telegram, the channel and Hugging Face, and says what is wrong |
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
| `python modelvault.py sync` | Adds models that another PC stored, and takes over their categories |
| `python modelvault.py category <number> [name]` | Shows or changes a model's category. Add `--uncensored` or `--no-uncensored` for the label |
| `python modelvault.py group` | Makes the private storage group, after asking. Run it again for a new invite link or to put back a missing topic |
| `python modelvault.py import <manifest>` | Adds a model back to the catalogue. Also takes a recovery kit folder |
| `python modelvault.py publish <number>` | Makes a stored model public on GitHub. Shows the size and licence, then asks |
| `python modelvault.py unpublish <number>` | Takes a public model down again. Asks first |
| `python modelvault.py published` | Lists the public models |
| `python modelvault.py setup` | Connects Telegram |
| `python modelvault.py setup --previous` | Goes back to the Telegram settings from before the last change |
| `python modelvault.py setup --github` | Chooses the public GitHub repo for `publish` |
| `python modelvault.py selftest` | Tests the connection with dummy data |

If a transfer stops, run the same command again. Finished parts are kept.

`mirror` needs a Hugging Face token with write access. Log in with `.venv\Scripts\hf auth login`.

A recovery kit holds the lists of your archives, in case the PC and the lists in the channel are both lost. It holds no models and no login, but it names your models and channel, so keep it private.

## Making models public

Everything you store stays private in Telegram. `publish` copies one model from there to a public GitHub repo, where anyone can download it without an account. It is streamed through memory, like archiving, and only becomes public once GitHub's checksum of every file matches yours. `unpublish` deletes the public copy and keeps the private one.

Set it up once on each PC:

1. Make an empty public repo on GitHub. It should hold nothing but models. ModelVault keeps the list of them there, in `models.json`.
2. Run `.venv\Scripts\python modelvault.py setup --github`, or choose **Set up publishing** on a model's page.
3. The page that opens explains how to make a key that can only change that one repo. Paste it there, never into a chat.

The key is encrypted for your Windows account and only sent to GitHub. Make a separate key for each PC, so you can cancel one without stopping the other. Every PC with a key for the repo can take down any model in it.

- **ModelVault refuses models that were gated**, that Hugging Face disabled, or whose licence isn't on its short list of licences that clearly allow sharing, such as Apache 2.0 and MIT. Llama and Gemma licences add conditions, so those models are refused too.
- Files over 1.89 GB are published in parts, because GitHub allows less than 2 GB per file. The download site gives visitors a command that joins and checks them.
- A model can have up to 1000 files and parts. GitHub sets no limit on total size or downloads for releases, but it can take down a repo or restrict an account, for example after a complaint.
- Publishing uses twice the model's size in data: once down from Telegram, once up to GitHub.

### The public download site

`public-site` is a separate website for visitors. It reads `models.json` from the models repo and links to the files on GitHub. It never connects to ModelVault or Telegram, and doesn't mention them.

Its home page shows the newest model's largest file as cubes in 3D, with the bits of the file's checksum as the pattern, and tells how the downloads work while you scroll. Visitors who ask for less motion, or whose browser has no WebGL, get the flat pattern. `public-site/three.js` is three.js 0.188.0 cut down with esbuild to the parts that `scene.js` imports. To use another part of it, make that file again.

The download commands use a separate folder in Downloads for each repository and commit. They skip matching files and stop if an existing destination has different contents. Move the conflicting file before retrying. Downloads started with the old commands stay in their original folder.

Visitors can search, sort, pick a category and filter by family, format, quantization, licence and file size. A filter only shows when it would separate the models. The address keeps the choices, so a filtered list can be shared. Parameters and similar facts show for models published with 1.4.0 or newer.

Copy `public-site/config.example.json` to `public-site/config.json` and fill in the site's name and the address of your list. Git ignores that file, because it names the account with the models. Then put the folder on any static host, as its own project. On Vercel, run this inside `public-site`:

```powershell
vercel deploy --prod
```

A model shows up a few minutes after publishing, because GitHub keeps the old list for a while.

## Recovery

**An upload stopped.** Resume checks saved Telegram messages and uploads missing or incorrectly sized parts again. Run `verify` after storage to check the full contents.

**A restore stopped.** Run the same restore again with the same catalogue and destination. It can reuse temporary files it recorded for that restore. Old untracked `.modelvault-partial` files are left alone and may take up extra space.

**The original is gone.** Run `restore`. It reads Telegram first. If Telegram can't supply a part, it tries your drive copy, then your private Hugging Face copy, then the original. Every part must match its hash, whichever copy it came from. To choose one yourself, add `--from drive` (or `telegram`, `mirror`, `original`).

**`verify` says a model is damaged.** Run `repair`. It needs one other working copy of the damaged part. If repair stops while saving the manifest, run it again on the same PC. `verify` refuses until that is done, and Health says which archive it is. Sync follows the repair revisions in order. Keep the MANIFEST messages in the channel so other computers can follow that history.

**This computer is lost.** Install ModelVault on the new one and run `setup` with the same Telegram account. Press Enter when it offers your old channel. If it doesn't find it, answer `n` to a new channel and post the code it shows in the old one. Then run `sync`, which rebuilds the list from the channel. With a bot login, `sync` can't search, so search the channel for `MANIFEST` yourself, download the manifest files and run `import` on each one. After that, `restore` works as before.

**Telegram is lost.** Only second copies can help then. A folder made by `export` holds the ordinary model files, so you can use it without ModelVault. Make one for every model you can't afford to lose.

Your settings and catalogue are in the `.modelvault` folder in your user folder. Deleting it doesn't delete the archive, and `sync` can rebuild the catalogue after you log in again.

## Limits and risks

- **Telegram could delete the channel or restrict the account.** Storing large files there isn't what it was made for, and there is no guarantee. If you log in with your own account, that account carries the risk.
- **It takes time.** The first real test ran at about 0.65 MB/s up and 1 MB/s down. At that speed, 10 GB takes more than 4 hours to archive and nearly 3 hours to verify.
- **It uses data.** Archiving uses twice the model's size: once down, once up. Verifying uses it once more.
- **Files are split into 1.89 GB parts** to stay under Telegram's 2 GB limit.
- **The computer must stay awake and online during a transfer.** You can close the browser when using the web page, but not the terminal window.
- **Hugging Face gives free accounts about 100 GB of private storage.** `mirror` refuses to go over that. It copies the whole repo, not only the version you archived.
- **`check` can't tell deleted from private.** Hugging Face gives the same answer for both.
- **Hugging Face limits how often you can search**, to about 500 requests every 5 minutes per internet connection. If you reach it, the page says how long to wait. What you type goes from your browser straight to Hugging Face.
- **Search labels describe what a repo says about itself.** ModelVault doesn't run or test models.
- **Gated models** need their terms accepted on Hugging Face first. ModelVault doesn't work around that.

## Keeping it private

- Anyone who has the `.modelvault` folder can use your Telegram login. Don't share it, sync it or commit it. The API hash in it is encrypted for your Windows account, but Telegram's session file isn't.
- Keep the channel private. `publish` never shares it: only the model's files, their names, sizes and checksums, and what kind of model it is become public.
- The web page only listens on this computer, and its link stops working when you close the terminal window.
- The Connect button only answers the one website you named in `connect`, and only browsers you allowed. Whoever can change that website could store models in your channel, so protect the account that hosts it.

## Development

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

The tests use fake versions of Telegram, Hugging Face and GitHub and never touch the real ones. To see the web page on fake data, run `.venv\Scripts\python tests\demo_web.py`. For the website with its Connect button, run `tests\demo_site.py`. For the public download site, run `tests\demo_public.py`.
