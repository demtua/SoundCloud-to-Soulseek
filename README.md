# sc2ss — SoundCloud playlist → Soulseek lossless downloader

Give it a SoundCloud playlist. For every track it:

1. reads the title / uploader / duration from SoundCloud (via [yt-dlp](https://github.com/yt-dlp/yt-dlp))
2. cleans the title into **artist** and **song** (`PREMIERE | Artist - Song (X Remix) [FREE DL]` → `Artist` / `Song (X Remix)`)
3. searches Soulseek using [aioslsk](https://github.com/JurgenR/aioslsk) (open-source Soulseek client, GPL-3.0)
4. keeps only **FLAC / WAV** files that really are that track
5. downloads the **biggest** matching file. If that peer doesn't start sending or stalls, it moves to the next biggest.

## SC2SS.exe (no Python needed)

`dist\SC2SS.exe` is the whole app in one file: copy it to any **Windows 10/11 64-bit** PC and
double-click it. Nothing to install.

- First start: Windows may say *"Windows protected your PC"* (the app isn't signed): click
  **More info → Run anyway**. Allow it in the firewall prompt too, otherwise fewer people can
  connect to you.
- Settings, Soulseek login, the Not downloaded list and the log are kept in `%APPDATA%\SC2SS`; downloads go to
  `Music\SC2SS` unless you pick another folder. Every user needs their own Soulseek account.
- To use your own logo, put `logo.png` (or `splash.png`) in `%APPDATA%\SC2SS`.
- `SC2SS.exe --selftest` checks that everything inside the exe works and writes the result to
  `%APPDATA%\SC2SS\selftest.txt`.

**Rebuilding** (after code changes, or when SoundCloud loading breaks and yt-dlp needs an
update): run `build_exe.bat`, or `build_exe.bat --update` to also update yt-dlp and aioslsk.
It also writes `dist\SC2SS-source.zip`: give that along with the exe if you share it, since
two bundled parts (aioslsk, mutagen) are GPL-licensed.

## Spotify (Liked Songs and your playlists)

Click **Spotify ▾** next to Load. The first time, a window walks you through a one-time setup
(about 3 minutes), needed because of Spotify's 2026 rules for apps:

1. Open [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) and log in.
2. **Create app**: name *SC2SS*, any description, Redirect URI
   **`http://127.0.0.1:43019/callback`** (click Add), tick **Web API**, agree, Save.
3. Copy the app's **Client ID** into SC2SS and click **Connect**. Your browser opens Spotify's
   login page; allow SC2SS and come back.

Then **Spotify ▾** lists your **Liked Songs** and your playlists; pick one and it loads like a
SoundCloud playlist. You can also paste `open.spotify.com/playlist/…` links or
`open.spotify.com/collection/tracks` (Liked Songs) and press Load.

- Spotify only lets apps read **Liked Songs and playlists you made or collaborate on**, and the
  account that created the app needs **Premium**. For someone else's (or Spotify's own) playlist:
  in Spotify, select its songs and add them to a playlist of your own, then load that one.
- The login is remembered (`spotify_token.json` next to the settings; no password is stored and
  no client secret is used). **Disconnect** is in Settings and in the Spotify menu.
- If Spotify says you aren't allowed: in your app's settings on the dashboard, open
  **User Management** and add your own Spotify email.

## Chromebook (and other Linux)

The `.exe` is Windows-only. On a Chromebook, SC2SS runs in its built-in Linux instead.

**Once, on the Chromebook:**
1. Turn on Linux: **Settings → About ChromeOS → Developers → Linux development environment →
   Turn on**. (School/work Chromebooks may have this blocked by the admin.)
2. Port forwarding, so other Soulseek users can connect to you (otherwise more tracks end up
   *unavailable*): **Settings → About ChromeOS → Developers → Linux development environment →
   Port forwarding**, add
   **TCP 60000** and **TCP 60001** (and **TCP 43019** if you'll use Spotify, for its login).
3. In the **Files** app, right-click **Downloads → Share with Linux**. SC2SS then saves music
   straight into *My files › Downloads › SC2SS*.
4. Copy `SC2SS-source.zip` to the Chromebook, open it in Files and copy the `SC2SS-source`
   folder into **Linux files**.
5. Open the **Terminal** app and type:

   ```
   bash SC2SS-source/sc2ss.sh
   ```

   The first time this installs Python and the libraries (a few minutes) and adds **SC2SS** to
   the app launcher (in the *Linux apps* folder). After that just open it from the launcher.

- Works on Intel and ARM Chromebooks. Needs the Linux to be Debian 12 or newer (the script says
  so if it's older: upgrade it in the same Developers settings).
- Settings and your login stay in the `SC2SS-source` folder; the Python setup lives in
  `~/.local/share/sc2ss`.
- **Show** and **Open folder** can't open the Files app from Linux, so they show where the
  file is instead (e.g. *My files › Downloads › SC2SS*).
- `bash SC2SS-source/sc2ss.sh --update` gets newer SoundCloud/Soulseek libraries,
  `--selftest` checks everything, `cli <options>` runs the command-line version,
  `--uninstall` removes it from the launcher.
- The same script works on Ubuntu, Debian, Mint and so on (it uses `apt` to install Python 3.11+
  with Tk if needed).

## Desktop app

Double-click **`SC2SS.bat`**. The first start installs the dependencies.

1. **Settings** (top right): enter your Soulseek username and password. A new username is
   registered on first login. Tick *Remember* to save them in `.env`.
2. Paste a SoundCloud playlist link and press **Load**. Tracks appear with artwork as they load.
   You can also load a `.txt` list with **Open .txt…**.
3. Tick tracks: click a row, **Select all / None / Invert**, or shift-click to select a range.
4. **Browse…** for a destination, choose FLAC and/or WAV, then **Download selected**.
5. The **Downloads** panel shows each track's status, file size and quality, the uploader, live
   speed and time left. Each row has **Cancel**, **Show** (open in Explorer) or **Retry**.
6. Tracks that couldn't be downloaded get one of two marks, each with its own tab:
   - **UNAVAILABLE**: the track *is* on Soulseek, but nobody could send it right now. The row
     says why, e.g. *"On Soulseek (3 sources) but can't be downloaded right now · 2 busy,
     1 refused"*. Try again later with **Retry all**.
   - **NOT ON SOULSEEK**: nobody online shares it in FLAC/WAV. If it exists in other formats the
     row says so, e.g. *"only MP3 found (4 files)"*.
7. If a download is stuck waiting or going badly and other good FLAC/WAV copies exist, the row
   shows **Change source (N)**. It opens a list of the other copies (size, quality, person, free
   slot or queue). Pick one, or **Next best source**, and the app drops the current person right
   away. A switch you make doesn't count toward "People to try", and that person isn't marked as
   unreliable.
8. **Not downloaded** (top right, with the count) opens a list of every track that couldn't be
   downloaded, **from all sessions** (and from command-line runs). Each one shows why, which
   playlist it came from, when it was last tried and how many times. A track leaves the list by
   itself once it's downloaded. From there you can:
   - **Retry** one track, or tick several (shift-click for a range) and **Download again**. With
     nothing ticked, **Retry all shown** tries everything in the current tab / search. They go into
     their playlist's folder under *Save to*, like a normal download.
   - Filter by **Unavailable at the moment** / **Not on Soulseek**, or search by artist, title or
     playlist.
   - **Copy list** or **Save as .txt…** (one `Artist - Title` per line, so **Open .txt…** loads it
     back), **Remove from list**, **Clear all…**. Double-click a track to open it on
     SoundCloud/Spotify; right-click for more.

   Stopped downloads and failed logins aren't added. The list is kept in `missed_tracks.json`
   next to the settings.

Settings also has *parallel downloads*, *minimum speed* (swap a slow peer for the next file),
*wait for busy peer*, *max length difference*, the listening port and a share folder.

The splash screen and window icon use your logo. The app looks for `assets\splash.png`, then
`assets\logo.png`, then any `*splash*.png` / `*logo*.png` in the project folder, so it finds
`dexter-splash.png`. A logo with a transparent background is centered with rising bubbles; an
opaque picture is shown full-screen.
Problems are logged to `sc2ss_gui.log`.

## Command line setup (Windows)

1. Install Python 3.10+.
2. Copy `.env.example` to `.env` and put in your Soulseek username and password.
   A username that doesn't exist yet is created on first login.
3. Double-click `run.bat` and paste a playlist URL. The first run installs the dependencies.

Or from a terminal:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m sc2ss "https://soundcloud.com/user/sets/playlist-name"
```

## Usage

```powershell
# 1. check how titles were parsed (doesn't touch Soulseek)
.venv\Scripts\python -m sc2ss URL --list

# 2. see what it would download, without downloading
.venv\Scripts\python -m sc2ss URL --dry-run

# 3. download
.venv\Scripts\python -m sc2ss URL
.venv\Scripts\python -m sc2ss URL --formats wav          # WAV only
.venv\Scripts\python -m sc2ss tracks.txt                 # text file, one "Artist - Title" per line
```

Files go to `downloads\<playlist name>\Artist - Title.flac`. Each run also writes
`_report.csv`, listing what was downloaded, from whom, and why any track failed. Tracks that
couldn't be downloaded are also added to the desktop app's **Not downloaded** list.
Running the same command again skips tracks you already have.

## How a file is chosen

A search result is accepted only if:

| check | why |
|---|---|
| extension is `.flac` / `.wav` | lossless only |
| every title word is in the **file name** | the folder might just be the album name |
| artist is somewhere in the path (folders count) | `Artist\Album\03 Song.flac` is fine |
| remix ↔ original are not mixed up | `Song (X Remix)` must say *X*; an original won't take someone's remix/bootleg/VIP |
| duration within 20 s of SoundCloud's (`--max-duration-diff`) | rejects album rips, live versions, DJ mixes |
| without a reported duration, size must fit a lossless bitrate for that length | same reason |

Accepted files are sorted **largest first**. For identical files, peers with a free upload slot
and higher speed go first. If no artist was found in the path but the duration matches to
within 3 s, the file is still accepted, ranked behind the artist-confirmed matches.

**Fastest source of the best quality.** Several people usually share the same file. Copies
within 3% of the same size count as the same quality. The app starts up to 3 of them at once,
compares their speed for about 6 seconds after the first one starts sending, keeps the fastest
and drops the rest. If none of them starts within 20 seconds, it races the next people of the
same quality. Only when nobody of that quality works does it move down to the next quality
and do the same there. People who didn't start in time (usually because they queued you) get a
patient try with the full wait at the very end.

**One file at a time per person.** Most Soulseek programs send each downloader one file at a
time and queue the rest. So the app never asks one person for two of your tracks at once: it
prefers someone free with the same quality, and if the best copy is only with someone already
sending you another track, the row shows **WAITING** and the download starts as soon as they're
done (up to 10 minutes, then it considers lower quality).

**Falling back to other people.** If a peer refuses ("File not shared.", banned...), can't be
reached within 30 s, doesn't start sending within the queue timeout, stalls, or sends a file
that isn't really FLAC/WAV, the next person on the list is tried, **including smaller /
lower-quality FLAC or WAV files** (e.g. 16-bit after 24-bit). Files within 3% of the same size
count as the same quality, and among those, people with a free upload slot go first. When
everyone found by one search has failed, the looser searches below are used to find more people.
Peers that refuse once are tried last on later tracks; twice (or banned) and they're skipped.

**Always real FLAC/WAV.** Only `.flac`/`.wav` results are considered, and every finished
download is checked by its contents: an MP3/AAC/OGG renamed to `.flac`, a WAV with compressed
audio inside, or a broken FLAC is deleted and the next person is tried. A `.flac` that is really
a WAV is saved as `.wav`.

**Search cleanup.** `VA` / `V/A` / `Various Artists`, vinyl positions like `A1`, `B2`, `B.1`
at the start of a title (or alone in brackets) and leading track numbers like `01.` are left
out of searches, matching and file names.

If the first search finds nothing it tries looser queries: `artist title remixer` →
`artist title` → `title remixer`.

## Options

| option | default | |
|---|---|---|
| `--formats` | `flac,wav` | allowed extensions |
| `--search-time` | 10 | seconds to collect results per search |
| `--queue-timeout` | 120 | give up on a peer that hasn't started sending after this many seconds |
| `--stall-timeout` | 60 | give up if a running transfer stops |
| `--max-attempts` | 10 | people to try per track (refusals and unreachable peers don't count) |
| `--max-duration-diff` | 20 | seconds; `0` disables the check |
| `--concurrency` | 2 | tracks processed in parallel |
| `--min-speed` | 0 | KB/s; a peer slower than this over 30 s is swapped for the next file (never the last option); 0 = off |
| `--port` | 60000 | listening port (also uses port + 1) |
| `--share DIR` | – | share a folder (or `SLSK_SHARE_DIRS` in `.env`) |
| `-v` | – | verbose protocol logging |

## Good to know

- **Search limit:** searches are capped at 30 per 220 s, because the Soulseek server
  temporarily bans clients that search faster. Big playlists take a while.
- **Sharing:** many Soulseek users won't upload to people who share nothing. Sharing a music
  folder with `--share` gets you more successful downloads.
- **Ports:** UPnP is tried automatically. If your router doesn't do UPnP, forward TCP
  `60000` and `60001`. Otherwise peers that are also behind NAT can't connect to you.
  If 60000/60001 are taken by another program, SC2SS uses the next free pair (60002/60003, …)
  and says so next to "Logged in".
- **One SC2SS at a time:** starting it again while it's open offers to switch to the open
  window, or to close it and start the new one (handy after an update). Two copies can't share
  the Soulseek connection, and the same account logged in twice kicks the other one.
- **Connection:** SC2SS pings the Soulseek server every minute, so routers that cut idle
  connections don't log it out every few minutes.
- **Private playlists:** use the full secret share link (`.../sets/name/s-XXXXX`).
- Only download music you have the right to download.

## Tests

```powershell
.venv\Scripts\pip install pytest
.venv\Scripts\python -m pytest tests
```
