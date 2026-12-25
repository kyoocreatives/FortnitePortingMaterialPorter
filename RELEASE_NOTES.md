An unofficial fork of [FortnitePorting](https://github.com/h4lfheart/FortnitePorting) that rebuilds Fortnite's materials in Blender from their Unreal material graphs, and adds LEGO Fortnite and Rocket Racing content. Please don't report its problems on FortnitePorting's repository.

**Install:** download `FortnitePortingMP.exe` below and run it (Windows x64, no installer). Windows may warn about an unsigned app: *More info > Run anyway*. It runs beside an installed FortnitePorting, with its own settings (`%APPDATA%\FortnitePorting MP`) and its own Blender plugin (`fortnite_porting_mp`), installed from the Plugins page as in FortnitePorting. Exact materials need Blender 5.0 or newer; older Blender gets FortnitePorting's shaders.

**Version numbers:** versions now read like `fpv-4.3.5/mpv-1.13.0`: the FortnitePorting version this fork is merged with, then the fork's own version. They replace `4.0.0-mp.N`.

**This release**
- Alias and Caper: their styles can be picked on the asset's page and export as in the game. That covers the skin, the headgear, the headgear, jumpsuit and accessory colours, and a spray for each slot (the outfit's own, none, or any spray in the game).
- Anime characters can be lit by lamps: turn on Cel Shading in a point, spot or area lamp's settings, up to 16 lamps. Each has its own strength, colour, radius and reach into the shadow.

**1.18.0**
- Shell fur on any mesh: several fur zones per object, picked by texture, colour, material slot or bone, each with its own show/hide button. New inputs for softness, fluffiness, smoothness, subsurface, tip lightness and curl, and presets (Wool, Curl Wool and others). Density is per metre, so strands keep their size on every part.
- Smart Select (Shift Alt L in Edit Mode): selects the part under the mouse by colour and folds; the wheel resizes it.
- Building pieces can be built plank by plank with a Construction slider, show the game's blue preview, and use the game's edit grid.
- New Gameplay Actors tab: the storm, shield bubbles and other deployed actors export whole.
- Materials the game ships without a graph are rebuilt from their compiled shaders.
- Screen effects attach to the scene camera, and post process materials export without a mesh.
- Skins import faster into a scene that already has content.
- Export onto a mesh: a missing UV map copies the last one, as the game does.

**Since 1.17.0**
- Winterfest lodge: walls, beams, roof and porch have their colours again (they came out white), and some pieces no longer show a grey test grid. Other buildings that use the game's newer texture data get their tints too.
- Map objects with several materials get each one on the right part when the level replaces them (the lodge's windows had their inner and outer glass swapped).
- Winterfest lodge map: the fog is see-through again; it was drawn as large solid balls.
- Fortnite 44.10: layered materials (several texture layers blended together) and some dithers are read correctly again.
- LEGO houses and other whole builds (such as Galactic Lodge) export the finished build; they came out empty.
- Fortnite 44.10: LEGO outfits import again (they stopped with "no Mutable model").
- Fortnite 44.10: Rocket Racing cars get their colours and parts from the game's data again.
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
