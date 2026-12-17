# Workshop, media and sync tools

Every module has its own screen under **Apps** and its own tool JARVIS can use when you ask in words.
Install the programs once with `scripts\media\install_media.ps1` (add `-Audiobooks` for ebook2audiobook); the Motion tool has its own `scripts\media\install_motion.ps1` (Node + HyperFrames + FFmpeg).
A program JARVIS can't find can be pointed at in `config.yaml`:

```yaml
programs:
  upscayl: C:\Program Files\Upscayl\resources\bin\upscayl-bin.exe
  openscad: C:\Program Files\OpenSCAD\openscad.exe
  rclone: C:\Tools\rclone.exe
  ebook2audiobook: C:\Users\you\ebook2audiobook
workshop:
  board: 2800x2070      # full board size, mm
  kerf: 4               # saw blade, mm
  printer: 220x220x250  # 3D printer bed, mm
  currency: EUR
```

| Screen | Tool(s) | Program | Asks first |
|---|---|---|---|
| Workshop | `workshop`, `workshop_prices` | none (FreeCAD for STEP, Blender for a picture, if installed) | never |
| Upscale | `upscale` | Upscayl (`upscayl-bin`, Vulkan) | never |
| OpenSCAD | `openscad_run` | OpenSCAD | scripts that read other files (`import`, `include`, `use`, `surface`) |
| Sketches | `sketch` | none; Excalidraw to edit (Business apps > Excalidraw, or excalidraw.com) | never |
| OBS Studio | `obs` | OBS 28+ (obs-websocket 5) | going live, unless you said stream / go live |
| Music | `music` | Pear Desktop (winget id th-ch.YouTubeMusic), API Server plug-in (port 26538) | never |
| Audiobooks | `audiobook` | ebook2audiobook (folder or Docker image); audiobookshelf in Business apps | never |
| Sync | `cloud`, `syncthing` | rclone, Syncthing | `cloud sync` (mirroring deletes extra files in the target) |
| Motion | `motion_make` | Node.js 22+, HyperFrames, FFmpeg (`scripts\media\install_motion.ps1`) | compositions that reach outside the GSAP CDN (file://, fetch, non-cdnjs src) |

## Workshop

From "sketch a small wooden cabinet" (or the form) one job folder in `workspace\workshop\` gets:

- `shop-drawing.pdf/.png/.svg`: A3, front (doors off), side section and top views at a standard scale, every
  dimension, parts table, notes on joints, shelf pins and hinges, title block.
- `sketch.excalidraw` + `sketch.png`: the whiteboard version.
- `cut-list.csv`, `nesting.png` and pages in the pack: every part laid out on full boards with the saw kerf.
- `hardware.csv`: confirmat screws and caps, hinges (2/3/4 by door height), shelf pins, back screws, feet,
  handles, edge banding (+10 %), boards. Priced only from your list (Apps > Workshop > Prices,
  `data\workshop\prices.json`); an item without a price says so.
- `build-steps.png` + pages in the pack: a picture per step with the new parts in orange.
- `model.stl` (full size), `print-1toN.stl` (fits the printer bed; thin parts thickened to 1.2 mm),
  `model.step` + `model.FCStd` via FreeCAD, `render.png` + `model.blend` via Blender.
- `workshop-pack.pdf`: everything above in one file to print.

Sizes are the outside: width x height x depth, doors and back included. Defaults: 600 x 450 x 300, 18 mm board.
Construction: sides full height, top and bottom between the sides, adjustable shelves 20 mm back from
the front, 3 mm HDF back screwed on, full-overlay doors with 3 mm gaps.

## Audiobooks

`audiobook make` starts ebook2audiobook in the background (a book takes hours on the processor: the
RX 5700 XT has no PyTorch support on Windows) and comes back at once; `audiobook status` shows how far it
is. Books go to `Music\Audiobooks\<title>\`, which the audiobookshelf stack (Business apps) serves as `/audiobooks`.
