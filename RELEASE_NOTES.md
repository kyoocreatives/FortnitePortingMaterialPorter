An unofficial fork of [FortnitePorting](https://github.com/h4lfheart/FortnitePorting) that rebuilds Fortnite's materials in Blender from their Unreal material graphs, and adds LEGO Fortnite and Rocket Racing content. Please don't report its problems on FortnitePorting's repository.

**Install:** download `FortnitePortingMP.exe` below and run it (Windows x64, no installer). Windows may warn about an unsigned app: *More info > Run anyway*. It runs beside an installed FortnitePorting, with its own settings (`%APPDATA%\FortnitePorting MP`) and its own Blender plugin (`fortnite_porting_mp`), installed from the Plugins page as in FortnitePorting. Exact materials need Blender 5.0 or newer; older Blender gets FortnitePorting's shaders.

**Version numbers:** versions now read like `fpv-4.3.5/mpv-1.13.0`: the FortnitePorting version this fork is merged with, then the fork's own version. They replace `4.0.0-mp.N`.

**This release**
- Winterfest lodge: walls, beams, roof and porch have their colours again (they came out white), and some pieces no longer show a grey test grid. Other buildings that use the game's newer texture data get their tints too.
- Map objects with several materials get each one on the right part when the level replaces them (the lodge's windows had their inner and outer glass swapped).
- Winterfest lodge map: the fog is see-through again; it was drawn as large solid balls.
- Fortnite 44.10: layered materials (several texture layers blended together) and some dithers are read correctly again.
- LEGO houses and other whole builds (such as Galactic Lodge) export the finished build; they came out empty.
- Fortnite 44.10: LEGO outfits import again (they stopped with "no Mutable model").
- Fortnite 44.10: Rocket Racing cars get their colours and parts from the game's data again.

**Since 1.17.0**
- Updates in the app: from this version on, a new release downloads and installs itself when the app starts (a small window shows the progress), then the app opens again. No more downloading the exe by hand. The download must match the checksum GitHub lists for the release.
- Merged with FortnitePorting 4.3.10: command palette (Ctrl+K), level filters for builds, faster asset loading, new page navigation.
- Fortnite 44.10: idle effects of outfit parts read from their new data.
- Elimination effect follows its progress (dissolve and cubes grow from the origin), with cube controls.
- Effect replay: more renderer modes and emitter colours.

**What it adds**
- Exact materials, rebuilt from each material's Unreal graph. *Settings > Blender > Prefer FP Shaders for Characters* keeps FortnitePorting's shaders for character materials it has one for.
- Maps through Material Porter's map reader: actor components, overrides, custom primitive data, spline meshes, water bodies, level instances.
- Rocket Racing cars with their styles (tier, body colour, paint, decal, wheels).
- LEGO outfits (cooked and recipe figures, with face styles), LEGO emotes with animated faces, LEGO props and building sets, LEGO wildlife (needs LEGO Fortnite's optional content installed).
- Character rigs and physics: Fortnite's official body rig, face boards, deform correctives, dynamic bones, cloth and rigid bodies, with wind.
- No FortnitePorting account: its sign-in and chat are off. The app updates itself from this fork's releases.
