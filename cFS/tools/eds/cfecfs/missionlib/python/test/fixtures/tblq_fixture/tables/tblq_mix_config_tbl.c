/* Test fixture table for nasa/cFS#950 table queries. */
#include "cfe_tbl_filedef.h"
#include "tblq_mix_eds_typedefs.h"

TBLQ_MIX_MixTbl_t MixTbl = {
    .Armed = 1,
    .Item  = { .A = -128, .B = 0xFFFF },
    .Total = 0xFFFFFFFFFFFFFFFFULL
};

CFE_TBL_FILEDEF(MixTbl, TBLQ_MIX.Config, TBLQ_MIX mixed fixture, tblq_mix_config.tbl)
