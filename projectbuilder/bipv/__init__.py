"""BIPV: the model's host surfaces and the import of the partner's placed components.

    surfaces.surfaces_from_model(model) -> roof planes, outside wall faces, slabs (for hosts and yields)
    importer.load(path, model)          -> panels lifted onto the model (the only reader of the import format)
"""

from projectbuilder.general.engine import COMPONENT_KINDS as KINDS  # one kind list for every step

HOST_KIND = {"roof_tiles": "roof", "spandrel": "wall", "facade": "wall", "fins": "wall", "louvers": "wall",
             "railing": "slab", "floor": "slab"}
