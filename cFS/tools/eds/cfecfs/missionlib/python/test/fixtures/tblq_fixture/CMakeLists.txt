# EDS-only test fixture module for CFE_MissionLib table queries (nasa/cFS#950).
# It declares no software bus interfaces, so it adds no topic IDs.
project(TBLQ_FIXTURE C)

add_cfe_tables(tblq_fixture.a_config tables/tblq_a_config_tbl.c)
add_cfe_tables(tblq_fixture.a_limits tables/tblq_a_limits_tbl.c)
add_cfe_tables(tblq_fixture.b_config tables/tblq_b_config_tbl.c)
add_cfe_tables(tblq_fixture.mix_config tables/tblq_mix_config_tbl.c)
