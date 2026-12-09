# OnlineFix Manager 2.5.0

[![release](https://img.shields.io/github/v/release/ozhajaj51-droid/OnlineFixManager?color=43a51f)](https://github.com/ozhajaj51-droid/OnlineFixManager/releases/latest)
[![download](https://img.shields.io/github/downloads/ozhajaj51-droid/OnlineFixManager/total?color=4aa8e0)](https://github.com/ozhajaj51-droid/OnlineFixManager/releases)

Desktop browser + invisible installer for the **freetp.org** catalog. Every game on
the site is indexed locally; one button downloads the online-fix package, puts the
files where they belong, and finishes without a single setup window.

## Run it

```
dist\OnlineFixManager.exe
```

That is the whole install - double-click, no Python needed. To run from source
instead: `run.bat` (needs Python 3.10+). To rebuild the exe: `build_exe.bat`.

**One prompt, at launch.** The exe asks for administrator rights once when it
starts (Windows' own UAC). That is what makes everything after it invisible: an
elevated app can run and drive the fix installers without a second prompt. Say no
and the app still opens, just limited to folders you can already write.

## No browser window, ever

freetp.org puts its mirrors behind a 30 s counter and a Cloudflare Turnstile check.
The app handles that itself, with nothing on screen:

1. it starts your installed Edge (or Chrome) with its **own profile**, its own
   debugging port, and the window moved off-screen - no taskbar entry appears. The
   profile is kept between runs so the gate's clearance cookies make later
   installs clear in seconds instead of a cold minute;
2. it waits while Turnstile passes on its own for that clean, non-automated session
   (typically ~25-30 s), never solving a captcha by force;
3. it clicks the site's download button through CDP, then reads the signed
   `do=download` link out of the page and streams the file with requests using the
   session cookies - or takes the file the browser already saved;
4. the profile is deleted afterwards.

Measured on this machine: gate cleared at 26 s, file pulled at 38 s, zero windows.
If Cloudflare ever refuses outright, the app reports it in the log and **LOCAL**
takes a package you saved. It never opens your desktop browser.

## Auto update

The build carries its own version and the repo it came from. On start it asks
`api.github.com/repos/ozhajaj51-droid/OnlineFixManager/releases/latest`:

- newer tag than the running build → downloads `OnlineFixManager.exe` from the
  release asset with a progress counter;
- writes a tiny batch helper that waits for the app to exit, `copy /y` over the
  running exe, and starts it again - then closes itself;
- if the update is disabled or it runs from source, the header just shows an
  **UPDATE x.y.z** button and the log says why.

SETTINGS has the two switches: `check_updates` and `auto_install_updates`.

## When silent flags don't take, it drives the installer

Not every fix responds to `/VERYSILENT /DIR=`. After a silent run the app compares
the game folder before and after (path, size and mtime - an overwritten file counts):

- files changed → done, nothing was on screen;
- nothing changed, or the builder is unknown → it **opens the installer hidden** and
  does what a person would: writes the detected game folder into every path box it
  finds, then clicks Next/Install on each page until the process exits.

The wizard is driven by window messages, never by typing into your desktop, so it
can stay invisible the whole time. Every step is bounded: a page that does not
change and a folder that stops growing for 3 minutes ends the wait, and the install
finishes with whatever landed. Then it re-checks the folder and launches the game.

## Fix package first, repack only as a last resort

Each freetp article carries two kinds of mirror:

| mirror | what it is | size |
|---|---|---|
| `...Multiplayer-Fix-Online....exe` | the actual online fix | 1-3 MB |
| `....torrent` | full game repack | 0.5-30 GB |

The app reads the file name/type/size off each mirror's gate page before touching
anything and picks the **smallest non-torrent package** - so it applies the fix to
the game you already have instead of dragging a whole repack down the wire. The
torrent is only used when a page truly has no separate fix.

Fix .exe packages are recognised as Inno/NSIS self-installers and run with
`/VERYSILENT /DIR="<game folder>"`; the repack path stays as the fallback.

## Torrents are the real payload

Every freetp mirror turns out to be a `.torrent` (Pioneer/FitGirl style repacks), not
a zip. So the app ships a torrent engine:

- `assets/aria2c.exe` (aria2 1.37, bundled) is used headless - no client to install;
- the gate's `.torrent` is fed straight to it, percent progress parsed from stdout,
  stalled swarms abort after 15 idle minutes;
- when the repack lands, its `setup.exe` is recognised (Inno Setup in practice) and
  run with `/VERYSILENT /DIR="<game folder>"`;
- repacks that demand administrator rights trigger **one** Windows UAC prompt and
  then run invisible - everything after that is unattended.

If no game folder is known the app creates one under
`%APPDATA%\OnlineFixTool\games\<title>` and installs there.

## One click, start to finish

`INSTALL` is the whole interaction:

| clock | what happens |
|---|---|
| 0 s | mirror resolved; if it is gated, the hidden Edge session starts |
| ~30 s | Turnstile clears by itself, the file streams down |
| ~35 s | package unpacked, files mirrored into the game folder |
| ~40 s | the package's installer runs headless with the folder already passed |
| ~45 s | the game executable is found and **started** |

If the library scan does not know the game, a bounded disk walk finds the folder
itself (depth 5, 25 s cap), so a Steam install outside the registry still lands.
Nothing to accept, nothing to browse, nothing to confirm.

## The installer is invisible

Clicking **DOWNLOAD + INSTALL** is the only click:

1. mirror resolved, archive streamed with a progress bar;
2. unpacked (zip natively, rar/7z through installed 7-Zip or WinRAR);
3. package files mirrored straight into the game folder - sub-folders kept,
   `unins*`/`vcredist`/redist junk dropped;
4. the package's own installer, if it has one, is then run **headless**:
   Inno Setup `/VERYSILENT /DIR=`, NSIS `/S /D=`, 7-Zip SFX `-y -gm2 -o`,
   WinRAR SFX `-s -d` - launched with `CREATE_NO_WINDOW` + `SW_HIDE` and no
   console, waited on, exit code logged;
5. unknown/custom installers are driven page by page with the folder already
   filled in - still with nothing on screen;
6. the game executable is located and the PLAY button lights up.

No prompt, no wizard, no "select folder" - apart from the one UAC at launch.

## Catalog

The full freetp.org index (~3,255 titles, 34 pages) is crawled into SQLite once,
then kept fresh with quick syncs. Search is instant and offline; covers are cached
on disk (`%APPDATA%\OnlineFixTool\cache`) so the grid paints immediately.

- left rail: site sections and genre counts
- 24 cards per page, PREV/NEXT, double-click a card to install straight away
- SETTINGS: download folder, cache size, free space, disk report, behaviour toggles,
  FULL RESYNC, OPEN FOLDER

## Install detection

Steam libraries (registry + `libraryfolders.vdf`), the Windows uninstall registry,
and shallow scans of game roots on every drive. Token-overlap plus substring
scoring, case-insensitive dedupe, scaffolding filtered. Override any time with the
folder box, BROWSE or RESCAN. Detection also runs again at install time from the
catalog name, so a wrong pick self-corrects.

## Files

```
dist/OnlineFixManager.exe   ready-to-run build
build_exe.bat               rebuilds the exe (PyInstaller + icon + assets)
main.py                     entry point
app/catalog.py              freetp.org index crawler, SQLite store, queries
app/covers.py               threaded cover loader with disk cache
app/ui.py                   dark shell: rail, card grid, detail panel, settings
app/site.py                 article + mirror probing
app/detect.py               Steam/registry/disk install discovery
app/installer.py            download, extract, silent ghost install, launch
app/theme.py                palette, fonts
app/widgets.py              rounded buttons, progress bar
app/config.py               settings in %APPDATA%\OnlineFixTool\config.json
assets/icon.ico             app icon
tools/make_icon.py          regenerates the icon
```

## Gotchas

- 7-Zip or WinRAR needed for .rar/.7z packages; .zip works out of the box.
- freetp.org gates some mirrors behind registration; those open in the browser and
  the app picks the archive up from Downloads automatically.
- Windows Defender may flag online-fix payloads. That is the package, not the tool.
- Activity is written to `%APPDATA%\OnlineFixTool\activity.log`.
- Delete `%APPDATA%\OnlineFixTool\catalog.db` to force a fresh index.
