
MODEL_DEFINITIONS = {
    "IN 1": {
        "script": "FEA_auto_geom_IN 1.py",
        "args": ["l", "b", "t", "OFHC_L_mid", "l_optics", "b_optics", "kaicao", "cao_optics", "cao_kuan", "cao_height"],
        "ui_args": ["l", "b", "t", "OFHC_L_mid", "l_optics", "b_optics", "kaicao", "cao_optics", "cao_kuan", "cao_height"],
        "uses_side_convection": False,
        "uses_inga_mesh": False,
        "preview": {"has_inga": False, "copper_count": 2, "has_slot": True, "has_holes": False, "slot_type": "side"},
    },
    "INGA 1": {
        "script": "FEA_auto_geom_INGA 1.py",
        "args": ["l", "b", "t", "OFHC_L_mid", "l_optics", "b_optics", "inga_opt", "l_ingac", "kuan_ingac", "shen_ingac", "xiakuan_ingac", "r", "height_inga", "notch_enabled", "notch_optics", "notch_top_shen", "notch_side_shen", "notch_t"],
        "ui_args": ["l", "b", "t", "OFHC_L_mid", "l_optics", "b_optics", "inga_opt", "l_ingac", "kuan_ingac", "shen_ingac", "xiakuan_ingac", "r", "height_inga", "notch_enabled", "notch_optics", "notch_top_shen", "notch_side_shen", "notch_t"],
        "uses_side_convection": False,
        "uses_inga_mesh": True,
        "preview": {"has_inga": True, "copper_count": 1, "has_slot": True, "has_holes": False, "slot_type": "inga_notch"},
    },
    "INGA 3": {
        "script": "FEA_auto_geom_INGA 3.py",
        "args": ["l", "b", "t", "OFHC_L_mid", "OFHC_L_side", "GAP_CU", "dw_length", "kong_height", "kong_length", "l_optics", "b_optics", "inga_opt", "l_ingac", "kuan_ingac", "shen_ingac", "xiakuan_ingac", "r", "height_inga"],
        "ui_args": ["l", "b", "t", "OFHC_L_mid", "OFHC_L_side", "GAP_CU", "dw_length", "kong_height", "kong_length", "l_optics", "b_optics", "inga_opt", "l_ingac", "kuan_ingac", "shen_ingac", "xiakuan_ingac", "r", "height_inga"],
        "uses_side_convection": True,
        "uses_inga_mesh": True,
        "preview": {"has_inga": True, "copper_count": 3, "has_slot": True, "has_holes": True, "slot_type": "inga"},
    }
}
