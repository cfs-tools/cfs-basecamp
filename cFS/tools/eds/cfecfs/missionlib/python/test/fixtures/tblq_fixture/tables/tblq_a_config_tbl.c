/* Test fixture table for nasa/cFS#950 table queries. Values are chosen so
 * byte order and field offsets are easy to recognize in the encoded file. */
#include "cfe_tbl_filedef.h"
#include "tblq_a_eds_typedefs.h"

TBLQ_A_ConfigTbl_t ConfigTbl = {
    .Enable = 1,
    .Period = 0x11223344,
    .Offset = -2,
    .Gain   = 1.5f,
    .OpMode = TBLQ_A_Mode_ACTIVE,
    .Name   = "ABC",
    .Values = { 0x0102, 0x0304, 0xA0B0 }
};

CFE_TBL_FILEDEF(ConfigTbl, TBLQ_A.Config, TBLQ_A config fixture, tblq_a_config.tbl)
