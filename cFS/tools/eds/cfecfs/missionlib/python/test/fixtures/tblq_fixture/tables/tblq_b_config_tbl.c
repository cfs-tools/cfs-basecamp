/* Test fixture table for nasa/cFS#950 table queries. */
#include "cfe_tbl_filedef.h"
#include "tblq_b_eds_typedefs.h"

TBLQ_B_ConfigTbl_t ConfigTbl = { .Seed = 0x0102030405060708ULL, .Level = 0xEE };

CFE_TBL_FILEDEF(ConfigTbl, TBLQ_B.Config, TBLQ_B config fixture, tblq_b_config.tbl)
