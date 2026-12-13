"""A Niagara system replayed from its cooked asset.

This redoes what the engine does around the scripts. A system keeps one instance of a data set
that its two scripts (spawn once, update every tick) write the emitters' state into (age, loops,
execution state, particles to spawn). Each CPU emitter then runs its update script over its
particles and its spawn script over the new ones (niagara_vm runs the scripts). The scripts read
the engine's values (time step, owner transform, particle counts) from constant blocks laid out
as the engine's structs, their own parameters from a store the asset cooks with each script, and
their curves from data interfaces.

The asset comes as the app exports it: the package's exports, each {name, type, outer, props}, in
package order (a reference's ObjectPath ends in the export's index).

GPU emitters keep a compiled compute shader instead of a script: niagara_gpu runs it (niagara_dxbc);
one that reads the scene or view is approximated from what the asset keeps (niagara_gpu_standin). Stateless emitters have only
settings, and niagara_stateless works their particles out."""
from .datasets import (  # noqa: F401
    ACTIVE,
    COMPLETE,
    components,
    DISABLED,
    EMITTER_SIZE,
    GLOBAL_SIZE,
    HALVES,
    IDENTITY,
    INACTIVE,
    INACTIVE_CLEAR,
    Layout,
    NO_ID,
    OWNER_SIZE,
    QUALITY,
    rich,
    specifier_dict,
    Store,
    SYSTEM_SIZE,
    type_name,
    TYPES,
    zero_outputs,
)
from .interfaces import (  # noqa: F401
    Array,
    Camera,
    Curve,
    Distribution,
    INTERFACES,
    _kind,
    LIBRARY,
    _matrix_to_quaternion,
    _multiply,
    NoMesh,
    Nothing,
    ParticleRead,
    PlatformSet,
    quaternion,
    _Reader,
    RendererInfo,
    Skeleton,
    VectorField,
)
from .system import (  # noqa: F401
    Emitter,
    Handler,
    Ids,
    Script,
    System,
)
