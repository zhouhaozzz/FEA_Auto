class GeometryParameters:
    def __init__(self):
        self.l = 0.85
        self.b = 0.05
        self.t = 0.025

        self.l_optics = 0.5
        self.b_optics = 0.03

        self.inga_opt = 0.003
        self.l_ingac = 0.55
        self.kuan_ingac = 0.008
        self.shen_ingac = 0.01
        self.xiakuan_ingac = 0.5
        self.r = 0.03
        self.height_inga = 0.008

        self.cu_kuan_b = 0.003
        self.cu_height_long = 0.04
        self.cu_kuan_top = 0.012
        self.cu_height_short = 0.012
        self.cu_kuan_middle = 0.009
        self.cu_D = 0.006

        self.OFHC_L_mid = 0.12
        self.OFHC_L_side = 0.17
        self.GAP_CU = 0.005
        self.bottom_inga = 0.002
        self.OFHC_L_side_1 = 0.005
        self.OFHC_L_Length = 0.25

        self.dw_height = 0.007
        self.dw_length = 0.03
        self.kong_height = 0.013
        self.kong_length = 0.025

        self.notch_depth = 0.008
        self.notch_optics = 0.02
        self.notch_top_shen = 0.008
        self.notch_side_shen = 0.01
        self.notch_t = 0.008

        self.cu_pipe_length = 0.1

    def as_dict(self):
        return {
            "l": self.l,
            "b": self.b,
            "t": self.t,
            "l_optics": self.l_optics,
            "b_optics": self.b_optics,
            "inga_opt": self.inga_opt,
            "l_ingac": self.l_ingac,
            "kuan_ingac": self.kuan_ingac,
            "shen_ingac": self.shen_ingac,
            "xiakuan_ingac": self.xiakuan_ingac,
            "r": self.r,
            "height_inga": self.height_inga,
            "cu_kuan_b": self.cu_kuan_b,
            "cu_height_long": self.cu_height_long,
            "cu_kuan_top": self.cu_kuan_top,
            "cu_height_short": self.cu_height_short,
            "cu_kuan_middle": self.cu_kuan_middle,
            "cu_D": self.cu_D,
            "OFHC_L_mid": self.OFHC_L_mid,
            "OFHC_L_side": self.OFHC_L_side,
            "GAP_CU": self.GAP_CU,
            "bottom_inga": self.bottom_inga,
            "dw_height": self.dw_height,
            "dw_length": self.dw_length,
            "kong_height": self.kong_height,
            "kong_length": self.kong_length,
            "notch_depth": self.notch_depth,
            "notch_optics": self.notch_optics,
            "notch_top_shen": self.notch_top_shen,
            "notch_side_shen": self.notch_side_shen,
            "notch_t": self.notch_t,
            "cu_pipe_length": self.cu_pipe_length,
        }

    def extract_values(self):
        return list(self.__dict__.values())


class Convention:
    def __init__(self):
        self.conv_value = 5000
        self.temp_value = 22
        self.temp_valuem_start = 22
        self.temp_valuem_end = 22
        self.temp_valuem_step = 0.1
        self.temp_pipe = 22
        self.temp_pipe_start = 22
        self.temp_pipe_end = 22
        self.temp_pipe_step = 0.1

    def as_dict(self):
        return {
            "conv_value": self.conv_value,
            "temp_value": self.temp_value,
            "temp_valuem_start": self.temp_valuem_start,
            "temp_valuem_end": self.temp_valuem_end,
            "temp_valuem_step": self.temp_valuem_step,
            "temp_pipe": self.temp_pipe,
            "temp_pipe_start": self.temp_pipe_start,
            "temp_pipe_end": self.temp_pipe_end,
            "temp_pipe_step": self.temp_pipe_step,
        }

    def extract_values(self):
        return list(self.__dict__.values())
