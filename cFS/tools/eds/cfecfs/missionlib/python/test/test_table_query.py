"""
Regression tests for CFE_MissionLib table queries (nasa/cFS#950).

These run against real generated EDS databases, not mocks:

  * the stock mission database (default "basecamp"), which contains the
    cfe_testcase CFE_TEST tables and the CFE_TBL TableService provider, and
  * an optional fixture mission ("tblqtest") built by build_fixture_mission.sh,
    which adds packages exercising duplicate names, several components,
    unmapped table interfaces and packages without tables.

Environment:
  PYTHONPATH / LD_LIBRARY_PATH  must locate EdsLib, CFE_MissionLib and the
                                mission database libraries (see setvars.sh).
  TBLQ_MISSION                  stock mission name (default: basecamp)
  TBLQ_STOCK_TABLE_DIR          directory holding cfe_test_tbl.tbl (optional)
  TBLQ_FIXTURE_MISSION          fixture mission name, e.g. tblqtest (optional)
  TBLQ_FIXTURE_TABLE_DIR        directory holding the fixture .tbl files (optional)
  TBLQ_MISSION_CONFIG_XML       mission config.xml defining DATA_BYTE_ORDER (optional)

Tests that need an optional input are skipped, never silently passed.
"""

import gc
import os
import struct
import sys
import unittest
import weakref
import xml.etree.ElementTree as ET

import EdsLib
import CFE_MissionLib

STOCK = os.environ.get("TBLQ_MISSION", "basecamp")
STOCK_TABLE_DIR = os.environ.get("TBLQ_STOCK_TABLE_DIR")
FIXTURE = os.environ.get("TBLQ_FIXTURE_MISSION")
FIXTURE_TABLE_DIR = os.environ.get("TBLQ_FIXTURE_TABLE_DIR")
MISSION_CONFIG_XML = os.environ.get("TBLQ_MISSION_CONFIG_XML")

TABLE_IF = "CFE_TBL/Table"
SB_IFS = ("CFE_SB/Telecommand", "CFE_SB/Telemetry")


def open_mission(name):
    eds_db = EdsLib.Database(name)
    return eds_db, CFE_MissionLib.Database(name, eds_db)


def entry_name(eds_db, eds_id):
    """Qualified name of a data type, e.g. 'CFE_TEST/TestTable'"""
    # repr is "EdsLib.DatabaseEntry(b'<mission>','<PKG>/<Type>')"
    return repr(EdsLib.DatabaseEntry(eds_db, eds_id)).split(",")[-1].strip("')")


def packed_size(eds_db, type_name):
    """Packed size of a fixed-size EDS type, from its default instance"""
    return len(bytes(EdsLib.PackedObject(EdsLib.DatabaseEntry(eds_db, type_name)())))


def split_table_file(eds_db, raw):
    """Split a cFE table file into (fs_hdr, tbl_hdr, data) using EDS header definitions"""
    fs_len = packed_size(eds_db, "CFE_FS/Header")
    tbl_len = packed_size(eds_db, "CFE_TBL/File_Hdr")
    fs_entry = EdsLib.DatabaseEntry(eds_db, "CFE_FS/Header")
    tbl_entry = EdsLib.DatabaseEntry(eds_db, "CFE_TBL/File_Hdr")
    fs_hdr = fs_entry(EdsLib.PackedObject(raw[:fs_len]))
    tbl_hdr = tbl_entry(EdsLib.PackedObject(raw[fs_len : fs_len + tbl_len]))
    return fs_hdr, tbl_hdr, raw[fs_len + tbl_len :]


def topic_snapshot(mission_db):
    """All software bus topics as {interface: [(name, topic_id, data EdsId)]}"""
    result = {}
    for if_name in SB_IFS:
        intf = mission_db.Interface(if_name)
        result[if_name] = [(name, tid, intf.Topic(name).EdsId) for name, tid in intf]
    return result


class StockDatabaseTests(unittest.TestCase):
    """Tests against the unmodified mission database"""

    @classmethod
    def setUpClass(cls):
        cls.eds_db, cls.mdb = open_mission(STOCK)
        cls.tables = cls.mdb.Interface(TABLE_IF)

    # 1. Successful table discovery / 10. generic datatype resolution
    def test_discover_by_app_and_table(self):
        info = self.tables.Table("CFE_TEST", "TestTable")
        self.assertIsInstance(info, CFE_MissionLib.TableInfo)
        self.assertEqual(info.Name, "CFE_TEST/Application/TestTable")
        self.assertEqual(info.AppName, "CFE_TEST")
        self.assertEqual(info.ComponentName, "Application")
        self.assertEqual(info.TableName, "TestTable")
        self.assertEqual(entry_name(self.eds_db, info.EdsId), "CFE_TEST/TestTable")
        self.assertNotEqual(info.IntfEdsId, info.EdsId)
        fields = dict(EdsLib.DatabaseEntry(self.eds_db, info.EdsId)())
        self.assertEqual(sorted(fields), ["Int1", "Int2"])

    def test_discover_by_full_name(self):
        by_parts = self.tables.Table("CFE_TEST", "TestTable")
        by_name = self.tables.Table("CFE_TEST/Application/TestTable")
        self.assertEqual(by_parts, by_name)

    def test_interface_constructible(self):
        self.assertEqual(self.tables.Name, TABLE_IF)
        # Constructing it again returns the cached object
        self.assertIs(self.mdb.Interface(TABLE_IF), self.tables)

    # 2. Multiple tables within one application
    def test_multiple_tables_one_app(self):
        names = [t.TableName for t in self.tables.Tables("CFE_TEST")]
        self.assertEqual(names, ["Test1", "Test2", "Test3", "TestTable"])
        ids = {t.IntfEdsId for t in self.tables.Tables("CFE_TEST")}
        self.assertEqual(len(ids), 4)

    # 5./6. Unknown application and table names
    def test_unknown_application(self):
        with self.assertRaises(LookupError):
            self.tables.Table("NO_SUCH_APP", "TestTable")
        with self.assertRaises(LookupError):
            self.tables.Tables("NO_SUCH_APP")

    def test_unknown_table(self):
        with self.assertRaises(LookupError):
            self.tables.Table("CFE_TEST", "NoSuchTable")
        with self.assertRaises(LookupError):
            self.tables.Table("CFE_TEST/Application/NoSuchTable")
        with self.assertRaises(LookupError):
            self.tables.Table("CFE_TEST/NoSuchComponent/TestTable")

    def test_names_are_case_sensitive(self):
        with self.assertRaises(LookupError):
            self.tables.Table("cfe_test", "TestTable")
        with self.assertRaises(LookupError):
            self.tables.Table("CFE_TEST", "testtable")

    # 8. Empty and malformed identifiers
    def test_malformed_identifiers(self):
        value_errors = [
            ("", "TestTable"),
            ("CFE_TEST", ""),
            ("",),
            ("CFE_TEST",),
            ("CFE_TEST/TestTable",),
            ("CFE_TEST//TestTable",),
            ("/Application/TestTable",),
            ("CFE_TEST/Application/",),
            ("CFE_TEST/Application/TestTable/extra",),
            ("CFE_TEST/Application", "TestTable"),
            ("CFE_TEST", "Application/TestTable"),
            ("CFE_TEST", "Test\0Table"),
            ("CFE_TEST\0", "TestTable"),
            ("CFE_TÉST", "TestTable"),
            ("CFE_TEST", "Test™"),
        ]
        for args in value_errors:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    self.tables.Table(*args)

        type_errors = [(1,), (None,), (b"CFE_TEST", "TestTable"), ("CFE_TEST", 7)]
        for args in type_errors:
            with self.subTest(args=args):
                with self.assertRaises(TypeError):
                    self.tables.Table(*args)

        with self.assertRaises(TypeError):
            self.tables.Table()
        with self.assertRaises(TypeError):
            self.tables.Table("A", "B", "C")
        with self.assertRaises(TypeError):
            self.tables.Tables("CFE_TEST", "extra")
        with self.assertRaises(ValueError):
            self.tables.Tables("")
        with self.assertRaises(TypeError):
            self.tables.Tables(3)

    # 9. Non-table interface rejection
    def test_reject_non_table_component_interface(self):
        with self.assertRaisesRegex(TypeError, "CFE_SB/Telecommand"):
            self.tables.Table("CFE_TEST", "CMD")
        with self.assertRaisesRegex(TypeError, "CFE_SB/Telemetry"):
            self.tables.Table("CFE_TEST/Application/HK_TLM")

    def test_reject_software_bus_interfaces(self):
        for if_name in SB_IFS:
            intf = self.mdb.Interface(if_name)
            with self.subTest(interface=if_name):
                with self.assertRaisesRegex(TypeError, "CFE_TBL/Table"):
                    intf.Table("CFE_TEST", "TestTable")
                with self.assertRaisesRegex(TypeError, "CFE_TBL/Table"):
                    intf.Tables()

    def test_provider_interface_is_not_a_table(self):
        # CFE_TBL/TableService/General provides the interface and maps no data type
        names = [t.Name for t in self.tables.Tables()]
        self.assertNotIn("CFE_TBL/TableService/General", names)
        with self.assertRaisesRegex(ValueError, "concrete type"):
            self.tables.Table("CFE_TBL/TableService/General")

    def test_topic_on_table_interface_fails_cleanly(self):
        # previously a NULL dereference (segfault) in Topic() when no topic matched
        with self.assertRaises(RuntimeError):
            CFE_MissionLib.Topic(self.mdb, "CFE_SB/Telemetry", "CFE_TEST/Application/TestTable")
        with self.assertRaises(RuntimeError):
            self.tables.Topic("CFE_TEST/Application/TestTable")
        # a valid topic ID cannot be bound to the table interface
        _, tlm_id = next(iter(self.mdb.Interface("CFE_SB/Telemetry")))
        with self.assertRaisesRegex(TypeError, "not a software bus interface"):
            CFE_MissionLib.Topic(self.mdb, self.tables, tlm_id)
        self.assertEqual(list(self.tables), [])

    # 11. Deterministic enumeration
    def test_enumeration_sorted_and_repeatable(self):
        first = self.tables.Tables()
        self.assertEqual(first, sorted(first))
        self.assertEqual([t.Name for t in first], sorted(t.Name for t in first))
        self.assertEqual(len({t.Name for t in first}), len(first))
        for _ in range(5):
            self.assertEqual(self.tables.Tables(), first)
        # every per-application listing is a slice of the full listing
        for app in {t.AppName for t in first}:
            self.assertEqual(self.tables.Tables(app), [t for t in first if t.AppName == app])
        # every enumerated table resolves by name to the same result
        for t in first:
            self.assertEqual(self.tables.Table(t.Name), t)

    def test_enumeration_matches_fresh_database(self):
        eds_db, mdb = open_mission(STOCK)
        self.assertEqual(mdb.Interface(TABLE_IF).Tables(), self.tables.Tables())

    # 12. Empty table collections
    def test_application_without_tables(self):
        apps_with_tables = {t.AppName for t in self.tables.Tables()}
        self.assertNotIn("CFE_ES", apps_with_tables)
        self.assertEqual(self.tables.Tables("CFE_ES"), [])
        self.assertEqual(self.tables.Tables("CFE_TBL"), [])

    # 13. Binary packing and unpacking, against a file made by eds2cfetbl
    @unittest.skipUnless(STOCK_TABLE_DIR, "TBLQ_STOCK_TABLE_DIR not set")
    def test_unpack_eds2cfetbl_output(self):
        with open(os.path.join(STOCK_TABLE_DIR, "cfe_test_tbl.tbl"), "rb") as f:
            raw = f.read()
        fs_hdr, tbl_hdr, data = split_table_file(self.eds_db, raw)
        self.assertEqual(str(tbl_hdr["TableName"]), "CFE_TEST.TestTable")
        app, table = str(tbl_hdr["TableName"]).split(".")
        info = self.tables.Table(app, table)
        entry = EdsLib.DatabaseEntry(self.eds_db, info.EdsId)
        obj = entry(EdsLib.PackedObject(data))
        # values from cfe_testcase/tables/cfe_test_tbl.c
        self.assertEqual(int(obj["Int1"]), 0xF007)
        self.assertEqual(int(obj["Int2"]), 0xBA11)
        self.assertEqual(int(tbl_hdr["NumBytes"]), len(data))
        self.assertEqual(bytes(EdsLib.PackedObject(obj)), data)

    # 16./17./20. Existing software bus behavior and topic IDs are untouched
    def test_software_bus_interfaces_unchanged_by_table_queries(self):
        before = topic_snapshot(self.mdb)
        self.assertTrue(before["CFE_SB/Telecommand"])
        self.assertTrue(before["CFE_SB/Telemetry"])
        table_names = {t.Name for t in self.tables.Tables()}
        self.tables.Table("CFE_TEST", "TestTable")
        after = topic_snapshot(self.mdb)
        self.assertEqual(before, after)
        topic_names = {name for topics in after.values() for name, _, _ in topics}
        self.assertFalse(table_names & topic_names, "a table was assigned a topic")
        for name in table_names:
            for if_name in SB_IFS:
                with self.assertRaises(RuntimeError):
                    CFE_MissionLib.Topic(self.mdb, if_name, name)

    def test_existing_command_topic_api(self):
        cmd = self.mdb.Interface("CFE_SB/Telecommand")
        topic = cmd.Topic("CFE_ES/Application/CMD")
        self.assertGreater(topic.TopicId, 0)
        self.assertTrue(entry_name(self.eds_db, topic.EdsId).startswith("CFE_ES/"))
        noop = topic.GetCmdEdsId(0)
        self.assertTrue(entry_name(self.eds_db, noop).startswith("CFE_ES/"))

    def test_existing_telemetry_topic_api(self):
        tlm = self.mdb.Interface("CFE_SB/Telemetry")
        topic = tlm.Topic("CFE_ES/Application/HK_TLM")
        self.assertEqual(entry_name(self.eds_db, topic.EdsId), "CFE_ES/HousekeepingTlm")

    # 18./19. Repeated creation/destruction and object lifetime
    def test_table_info_outlives_database(self):
        eds_db, mdb = open_mission(STOCK)
        intf = mdb.Interface(TABLE_IF)
        info = intf.Table("CFE_TEST", "TestTable")
        intf_ref = weakref.ref(intf)
        del intf, mdb, eds_db
        gc.collect()
        # TableInfo holds plain values only; the ids stay valid for any
        # EdsLib.Database of the same mission
        self.assertEqual(info.Name, "CFE_TEST/Application/TestTable")
        self.assertEqual(entry_name(self.eds_db, info.EdsId), "CFE_TEST/TestTable")
        if intf_ref() is not None:
            # still cached by the long-lived class database; must be the same object
            self.assertIs(intf_ref(), self.tables)

    def test_no_reference_leaks(self):
        for _ in range(10):  # warm caches
            self.tables.Tables()
            self.tables.Table("CFE_TEST", "TestTable")
        gc.collect()
        refs = (sys.getrefcount(self.tables), sys.getrefcount(self.mdb), sys.getrefcount(self.eds_db))
        for _ in range(500):
            self.tables.Tables()
            self.tables.Table("CFE_TEST", "TestTable")
            self.tables.Table("CFE_TEST/Application/Test1")
            for bad in (("CFE_TEST", "Nope"), ("NOPE", "x"), ("CFE_TEST", "CMD"), ("a/b",)):
                try:
                    self.tables.Table(*bad)
                except (LookupError, TypeError, ValueError):
                    pass
        gc.collect()
        self.assertEqual(
            (sys.getrefcount(self.tables), sys.getrefcount(self.mdb), sys.getrefcount(self.eds_db)), refs
        )

    def test_repeated_database_creation(self):
        expected = self.tables.Tables()
        for _ in range(100):
            eds_db, mdb = open_mission(STOCK)
            intf = mdb.Interface(TABLE_IF)
            self.assertEqual(intf.Tables(), expected)
            del intf, mdb, eds_db
        gc.collect()

    def test_table_info_is_immutable_value(self):
        info = self.tables.Table("CFE_TEST", "TestTable")
        with self.assertRaises((AttributeError, TypeError)):
            info.EdsId = 1
        self.assertEqual(hash(info), hash(self.tables.Table("CFE_TEST/Application/TestTable")))
        self.assertEqual(len(info), 6)
        self.assertTrue(repr(info).startswith("CFE_MissionLib.TableInfo("))


@unittest.skipUnless(FIXTURE, "TBLQ_FIXTURE_MISSION not set (see build_fixture_mission.sh)")
class FixtureDatabaseTests(unittest.TestCase):
    """Tests against the fixture mission built by build_fixture_mission.sh"""

    @classmethod
    def setUpClass(cls):
        cls.eds_db, cls.mdb = open_mission(FIXTURE)
        cls.tables = cls.mdb.Interface(TABLE_IF)

    def full(self, name):
        return self.tables.Table(name)

    # 2. Multiple tables in one application
    def test_multiple_tables_one_app(self):
        names = [t.Name for t in self.tables.Tables("TBLQ_A")]
        self.assertEqual(names, ["TBLQ_A/Application/Config", "TBLQ_A/Application/Limits", "TBLQ_A/Aux/Config"])

    # 3. Identical table names across applications
    def test_same_name_different_applications(self):
        a = self.full("TBLQ_A/Application/Config")
        b = self.tables.Table("TBLQ_B", "Config")
        self.assertEqual(b.Name, "TBLQ_B/Application/Config")
        self.assertNotEqual(a.EdsId, b.EdsId)
        self.assertNotEqual(a.IntfEdsId, b.IntfEdsId)
        self.assertEqual(entry_name(self.eds_db, a.EdsId), "TBLQ_A/ConfigTbl")
        self.assertEqual(entry_name(self.eds_db, b.EdsId), "TBLQ_B/ConfigTbl")

    # 4. Applications with multiple components / 7. Ambiguous names
    def test_multiple_components(self):
        aux = self.full("TBLQ_A/Aux/Config")
        self.assertEqual(aux.ComponentName, "Aux")
        self.assertEqual(entry_name(self.eds_db, aux.EdsId), "TBLQ_A/LimitsTbl")
        # Limits only exists in one component, so the short form works
        self.assertEqual(self.tables.Table("TBLQ_A", "Limits").Name, "TBLQ_A/Application/Limits")

    def test_ambiguous_name_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.tables.Table("TBLQ_A", "Config")
        msg = str(ctx.exception)
        self.assertIn("ambiguous", msg)
        self.assertIn("TBLQ_A/Application/Config", msg)
        self.assertIn("TBLQ_A/Aux/Config", msg)

    # 9./10. Unmapped table interfaces are not tables
    def test_unmapped_interface(self):
        self.assertNotIn("TBLQ_A/Aux/Unmapped", [t.Name for t in self.tables.Tables()])
        with self.assertRaisesRegex(ValueError, "concrete type"):
            self.tables.Table("TBLQ_A", "Unmapped")

    # 12. Empty table collections
    def test_empty_collections(self):
        self.assertEqual(self.tables.Tables("TBLQ_EMPTY"), [])
        self.assertEqual(self.tables.Tables("TBLQ_NOTBL"), [])
        with self.assertRaises(LookupError):
            self.tables.Table("TBLQ_EMPTY", "Config")
        with self.assertRaises(LookupError):
            self.tables.Table("TBLQ_NOTBL", "Config")

    def test_other_declared_interface_is_not_a_table(self):
        # TBLQ_NOTBL/Stream carries one generic type like CFE_TBL/Table but is not a table
        stream = self.mdb.Interface("TBLQ_NOTBL/Stream")
        with self.assertRaisesRegex(TypeError, "CFE_TBL/Table"):
            stream.Tables()
        with self.assertRaisesRegex(TypeError, "CFE_TBL/Table"):
            stream.Table("TBLQ_NOTBL", "Feed")
        with self.assertRaisesRegex(TypeError, "not 'CFE_TBL/Table'"):
            self.tables.Table("TBLQ_NOTBL", "Feed")
        self.assertNotIn("TBLQ_NOTBL/Application/Feed", [t.Name for t in self.tables.Tables()])

    # 11. Deterministic enumeration including fixture packages
    def test_enumeration(self):
        listing = self.tables.Tables()
        self.assertEqual(listing, sorted(listing))
        self.assertEqual(
            [t.Name for t in listing if t.AppName.startswith("TBLQ_")],
            [
                "TBLQ_A/Application/Config",
                "TBLQ_A/Application/Limits",
                "TBLQ_A/Aux/Config",
                "TBLQ_B/Application/Config",
                "TBLQ_MIX/Application/Config",
            ],
        )

    # Components with both provided and required interfaces
    def test_mixed_provided_and_required(self):
        names = [t.Name for t in self.tables.Tables("TBLQ_MIX")]
        self.assertEqual(names, ["TBLQ_MIX/Application/Config"])
        config = self.tables.Table("TBLQ_MIX", "Config")
        self.assertEqual(config, self.tables.Table("TBLQ_MIX/Application/Config"))
        self.assertEqual(entry_name(self.eds_db, config.EdsId), "TBLQ_MIX/MixTbl")
        # the provided interface of the same type is the table service side, not a table
        with self.assertRaisesRegex(ValueError, "concrete type"):
            self.tables.Table("TBLQ_MIX", "Service")

    # 3. Software bus interfaces are never reported as tables
    def test_software_bus_interfaces_never_tables(self):
        table_names = {t.Name for t in self.tables.Tables()}
        for topics in topic_snapshot(self.mdb).values():
            for name, _, _ in topics:
                with self.subTest(topic=name):
                    self.assertNotIn(name, table_names)
                    with self.assertRaises(TypeError):
                        self.tables.Table(name)
                    app, _, local = name.split("/")
                    with self.assertRaises((TypeError, LookupError, ValueError)):
                        self.tables.Table(app, local)

    def test_bool_nested_uint64_bytes(self):
        bo = self.byte_order()
        _, tbl_hdr, data = split_table_file(self.eds_db, self.read_fixture_table("tblq_mix_config.tbl"))
        # 1-bit Boolean in the most significant bit, 7 padding bits, int8, uint16, uint64
        expected = b"\x80" + struct.pack(bo + "bHQ", -128, 0xFFFF, 2**64 - 1)
        self.assertEqual(data, expected)
        info = self.tables.Table("TBLQ_MIX", "Config")
        obj = EdsLib.DatabaseEntry(self.eds_db, info.EdsId)(EdsLib.PackedObject(data))
        self.assertEqual(str(obj["Armed"]), "True")
        self.assertEqual(int(obj["Item"]["A"]), -128)
        self.assertEqual(int(obj["Item"]["B"]), 0xFFFF)
        self.assertEqual(str(obj["Total"]), str(2**64 - 1))
        self.assertEqual(bytes(EdsLib.PackedObject(obj)), data)

    # Multiple mission databases in one process
    def test_two_missions_side_by_side(self):
        _, stock_mdb = open_mission(STOCK)
        stock = stock_mdb.Interface(TABLE_IF)
        self.assertIsNot(stock, self.tables)
        stock_names = {t.Name for t in stock.Tables()}
        fixture_names = {t.Name for t in self.tables.Tables()}
        self.assertFalse({n for n in stock_names if n.startswith("TBLQ_")})
        self.assertTrue(stock_names < fixture_names)
        with self.assertRaises(LookupError):
            stock.Table("TBLQ_B", "Config")

    # 20. No topic IDs: the fixture adds tables only, the SB topics match the stock mission
    def test_fixture_tables_consume_no_topics(self):
        _, stock_mdb = open_mission(STOCK)

        def names(mdb):
            return {k: [(n, tid) for n, tid, _ in v] for k, v in topic_snapshot(mdb).items()}

        self.assertEqual(names(self.mdb), names(stock_mdb))

    # 13. Packing and unpacking against eds2cfetbl output and an independent oracle
    def byte_order(self):
        if not MISSION_CONFIG_XML:
            self.skipTest("TBLQ_MISSION_CONFIG_XML not set")
        for define in ET.parse(MISSION_CONFIG_XML).iter():
            if define.tag.endswith("Define") and define.get("name") == "DATA_BYTE_ORDER":
                return {"littleEndian": "<", "bigEndian": ">"}[define.get("value")]
        self.fail("DATA_BYTE_ORDER not found in " + MISSION_CONFIG_XML)

    def read_fixture_table(self, filename):
        if not FIXTURE_TABLE_DIR:
            self.skipTest("TBLQ_FIXTURE_TABLE_DIR not set")
        with open(os.path.join(FIXTURE_TABLE_DIR, filename), "rb") as f:
            return f.read()

    def test_config_table_bytes(self):
        bo = self.byte_order()
        raw = self.read_fixture_table("tblq_a_config.tbl")
        _, tbl_hdr, data = split_table_file(self.eds_db, raw)
        self.assertEqual(str(tbl_hdr["TableName"]), "TBLQ_A.Config")

        # Independent oracle written from tblq_a.xml and tblq_a_config_tbl.c.
        # The Mode enumeration has no byteOrder attribute, so it is big endian
        # (the SEDS default); BASE_TYPES follow the mission DATA_BYTE_ORDER.
        expected = (
            struct.pack(bo + "B", 1)
            + struct.pack(bo + "I", 0x11223344)
            + struct.pack(bo + "h", -2)
            + struct.pack(bo + "f", 1.5)
            + struct.pack(">H", 2)
            + b"ABC".ljust(8, b"\0")
            + struct.pack(bo + "3H", 0x0102, 0x0304, 0xA0B0)
        )
        self.assertEqual(len(expected), 27)  # packed: no alignment padding
        self.assertEqual(data, expected)
        self.assertEqual(int(tbl_hdr["NumBytes"]), len(expected))

        info = self.full("TBLQ_A/Application/Config")
        entry = EdsLib.DatabaseEntry(self.eds_db, info.EdsId)
        obj = entry(EdsLib.PackedObject(data))
        self.assertEqual(int(obj["Enable"]), 1)
        self.assertEqual(int(obj["Period"]), 0x11223344)
        self.assertEqual(int(obj["Offset"]), -2)
        self.assertEqual(float(obj["Gain"]), 1.5)
        self.assertEqual(str(obj["OpMode"]), "ACTIVE")
        self.assertEqual(str(obj["Name"]), "ABC")
        self.assertEqual([int(v) for v in obj["Values"]], [0x0102, 0x0304, 0xA0B0])
        self.assertEqual(bytes(EdsLib.PackedObject(obj)), data)

        # build the same object from Python values and pack it
        fresh = entry(
            {
                "Enable": 1,
                "Period": 0x11223344,
                "Offset": -2,
                "Gain": 1.5,
                "OpMode": "ACTIVE",
                "Name": "ABC",
                "Values": [0x0102, 0x0304, 0xA0B0],
            }
        )
        self.assertEqual(bytes(EdsLib.PackedObject(fresh)), expected)

    def test_other_fixture_tables(self):
        bo = self.byte_order()
        cases = [
            ("tblq_a_limits.tbl", "TBLQ_A/Application/Limits", struct.pack(bo + "ii", -1000, 0x7F000001)),
            ("tblq_b_config.tbl", "TBLQ_B/Application/Config", struct.pack(bo + "QB", 0x0102030405060708, 0xEE)),
        ]
        for filename, name, expected in cases:
            with self.subTest(file=filename):
                _, tbl_hdr, data = split_table_file(self.eds_db, self.read_fixture_table(filename))
                self.assertEqual(data, expected)
                app, table = str(tbl_hdr["TableName"]).split(".")
                info = self.tables.Table(app, table)
                self.assertEqual(info.Name, name)
                obj = EdsLib.DatabaseEntry(self.eds_db, info.EdsId)(EdsLib.PackedObject(data))
                self.assertEqual(bytes(EdsLib.PackedObject(obj)), data)

    def test_truncated_table_data_is_rejected(self):
        info = self.full("TBLQ_B/Application/Config")
        entry = EdsLib.DatabaseEntry(self.eds_db, info.EdsId)
        with self.assertRaises(RuntimeError):
            entry(EdsLib.PackedObject(b"\x01\x02\x03"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
