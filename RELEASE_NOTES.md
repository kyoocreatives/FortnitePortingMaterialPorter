An unofficial fork of [FortnitePorting](https://github.com/h4lfheart/FortnitePorting) that rebuilds Fortnite's materials in Blender from their Unreal material graphs, and adds LEGO Fortnite and Rocket Racing content. Please don't report its problems on FortnitePorting's repository.

**Install:** download `FortnitePortingMP.exe` below and run it (Windows x64, no installer). Windows may warn about an unsigned app: *More info > Run anyway*. It runs beside an installed FortnitePorting, with its own settings (`%APPDATA%\FortnitePorting MP`) and its own Blender plugin (`fortnite_porting_mp`), installed from the Plugins page as in FortnitePorting. Exact materials need Blender 5.0 or newer; older Blender gets FortnitePorting's shaders.

**Version numbers:** versions now read like `fpv-4.3.5/mpv-1.13.0`: the FortnitePorting version this fork is merged with, then the fork's own version. They replace `4.0.0-mp.N`.

**This release**
Fortnite 44.00, FortnitePorting 4.3.7 and a wave of map, material and editor work:
- Reads Fortnite 44.00. Fetch Data falls back to a public AES archive, and loading goes on when the FP API is down.
- Merged with FortnitePorting 4.3.7 (builds section, EGL v2 launcher installs, series names).
- Maps import without freezing Blender, and faster: cells export side by side, shared LOD meshes, memory given back once exports stop.
- *Size By Object* (Settings > Blender): map textures only as large as their objects need.
- UEFN project maps: Blueprint props, landscapes, project Blueprints and cubemaps; mesh normals recomputed where the mesh asks.
- Materials: Substrate BSDFs, volume textures, UEFN texture colour adjustments, texture samples read the channels their wire picks, a pin's own constant when nothing is plugged in. Anime colours follow the view transform.
- Trees and props with a shadow proxy cast their shadow through it only.
- Game lights keep their falloff, colour and temperature; effect debris lands on the ground and point-light components light up; more island effect modules play.
- Water: each water body gets its own surface, depth measured against all ground.
- Editor: builds with grid placement and quick swap; landscape brushes paint layers on big quads; grass masks follow painted layers on custom terrains.
- Characters: AnimBP pose controls (LookAt, CopyBone, TwoBoneIK) export and replay without dynamics; the face's full DNA is written for UE's RigLogic.
- *Bridge Import* and the Unreal render bridge: for people with the access role on the Discord server, as for UEFN (Settings > Application > Discord).

**What it adds**
- Exact materials, rebuilt from each material's Unreal graph. *Settings > Blender > Prefer FP Shaders for Characters* keeps FortnitePorting's shaders for character materials it has one for.
- Maps through Material Porter's map reader: actor components, overrides, custom primitive data, spline meshes, water bodies, level instances.
- Rocket Racing cars with their styles (tier, body colour, paint, decal, wheels).
- LEGO outfits (cooked and recipe figures, with face styles), LEGO emotes with animated faces, LEGO props and building sets, LEGO wildlife (needs LEGO Fortnite's optional content installed).
- Character rigs and physics: Fortnite's official body rig, face boards, deform correctives, dynamic bones, cloth and rigid bodies, with wind.
- No FortnitePorting account: its sign-in, chat and updater are off. New releases of this fork are announced in the app.
