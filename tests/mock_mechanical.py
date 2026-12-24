"""Test double for the script interface. No Ansys imports and no physics."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock


class App:
    def __init__(self, **kwargs):
        assert kwargs == dict(version=242, private_appdata=True, copy_profile=False)

    def update_globals(self, g):
        for k in (
            "Ansys ContactType DataModelObjectCategory ExtAPI GeometryDefineByType Graphics GraphicsBackgroundType GraphicsImageExportFormat GraphicsResolutionType MechanicalEnums MechanicalUnitSystem Model NormalOrientationType Quantity SizingBehavior Tree ViewOrientationType WeakSpringsType"
        ).split():
            g[k] = MagicMock()
        names = [
            "Mirror (Mirror)",
            "OFHC_MID (OFHC_MID)",
            "optics_face",
            "ns_mirror",
            "ns_cu",
            "sanre_mid",
        ]
        kind = json.loads(Path("run_config.json").read_text(encoding="utf8"))[
            "colling_type"
        ]
        if kind != "IN 1":
            names += [
                "Inga (Inga)",
                "ns_inga",
                "inga_conn_mirror",
                "mirror_conn_inga",
                "inga_conn_ofhcm",
                "ofhcm_conn_inga",
            ]
        if kind == "IN 1":
            names += [
                "OFHC_NEG (OFHC_NEG)",
                "cu_conn_mirror_neg",
                "mirror_conn_cu_neg",
                "cu_conn_mirror_mid",
                "mirror_conn_cu_mid",
            ]
        if kind == "INGA 3":
            names += [
                "OFHC_NEG (OFHC_NEG)",
                "OFHC_POS (OFHC_POS)",
                "sanre_neg",
                "sanre_pos",
                "inga_conn_ofhcn",
                "ofhcn_conn_inga",
                "inga_conn_ofhcp",
                "ofhcp_conn_inga",
            ]
        g["Tree"].AllObjects = [SimpleNamespace(Name=n) for n in names]
        sol = g["Model"].Analyses[0].Solution
        sol.Status = "Done"

        def write(filename):
            f = Path(filename)
            heat = sol.Solve.call_count
            with f.open("w") as stream:
                stream.write("S (m)\tx\ty\tz\tValue\n")
                for i in range(201):
                    t = i * 0.65 / 200
                    if "Temperature" in f.name:
                        stream.write(f"{i}\t{t}\t0\t0\t{30 + t * heat}\n")
                    else:
                        stream.write(
                            f"{t}\t{t}\t0\t0\t{(t * t + int('face' in f.name)) * heat * 1e-6}\n"
                        )

        sol.GetChildren.return_value = [
            SimpleNamespace(Name="result", ExportToTextFile=write)
        ] * 3
        self.model = g["Model"]
        self.solution = sol

    def close(self):
        assert self.solution.Solve.call_count == len(
            json.loads(os.environ["STUDIO_WAVES"])
        )
        assert self.model.Mesh.GenerateMesh.call_count in (1, 2)
