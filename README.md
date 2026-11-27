# Classic Melee Restored

A mod for The Last of Us Part I on PC that makes Joel fight like he did in the original game.

If you played the original, you probably noticed that Part I is stingier with melee finishers. Joel rarely slams enemies into walls, the stairs throw never happens, and kicking someone off a bus roof is a once-in-a-playthrough thing. This mod brings that back.

## What you get
- Joel slams enemies against walls, counters, cars and low cover as often as in the original game.
- The stairs grab-and-throw is back: hit a human enemy standing a few steps above you and Joel can grab him and throw him down. The move was still in Part I's files, it just wasn't hooked up.
- The ledge kick shows up much more often. Punch an enemy once near an edge (a bus roof, a rooftop) and Joel can kick him off. It now works on humans too, not only on infected.
- Joel shouts again when he saves his companion. Hit the enemy that is grabbing Ellie and he lets out a "Let her go!" or a "Son of a bitch!", like in the original. The lines were still in the game, nothing was asking for them.

## Installing
1. Close the game.
2. Run `ClassicMeleeRestored.exe`.
3. Pick the game folder, the one with `tlou-i.exe` in it. In Steam: right-click the game, Manage, Browse local files.
4. Click Install and give it a minute.

To remove it, run the same exe and click Uninstall. Your original files come back exactly as they were.

If the game updates or you verify the files in Steam, the mod gets undone. Just run the exe again and click Install.

## How it works
`classic_melee_restored.py` does the actual work and `gui.py` is the small window around it.

The installer patches `tlou-i.exe` and `tlou-i-l.exe` to skip the extra checks Part I added to wall takedowns, and keeps a backup of each one. It also unpacks `build\pc\main\bin.psarc` so the game loads the scripts from a folder, then edits five of them to enable the stairs throw, loosen the ledge kick and bring back the rescue shout. No game files ship with this repo or the exe; everything is made from your own copy of the game.

You can also run it from a terminal:

```bat
ClassicMeleeRestored.exe install "<game folder>"
ClassicMeleeRestored.exe uninstall "<game folder>"
ClassicMeleeRestored.exe status "<game folder>"
```

## Building it yourself
You need 64-bit Python 3 on Windows. Run `build.cmd` and the exe shows up in `dist\`.

## Releases
Releases are made from GitHub: go to Actions, pick the Release workflow, click Run workflow and type the version (for example `1.0.1`). It builds the exe with that version, checks that it starts, and publishes a release tagged `v1.0.1` with the exe and a zip ready to upload to Nexus.

## License
MIT. See [LICENSE](LICENSE).
