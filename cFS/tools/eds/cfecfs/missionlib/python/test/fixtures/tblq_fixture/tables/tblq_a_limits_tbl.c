/* Test fixture table for nasa/cFS#950 table queries. */
#include "cfe_tbl_filedef.h"
#include "tblq_a_eds_typedefs.h"

TBLQ_A_LimitsTbl_t LimitsTbl = { .Low = -1000, .High = 0x7F000001 };

CFE_TBL_FILEDEF(LimitsTbl, TBLQ_A.Limits, TBLQ_A limits fixture, tblq_a_limits.tbl)
