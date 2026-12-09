"""
Tests for Basecamp's native EDS table file support (cfsinterface.cfefile).

Run from gnd-sys/app with the Basecamp Python environment (README) and the
EDS library variables from setvars.sh:

    python3 -m unittest tests.test_cfefile_tables -v

Environment:
  TBLQ_STOCK_TABLE_DIR    directory with cfe_test_tbl.tbl from the cFS build (required)
  TBLQ_FIXTURE_MISSION    fixture mission name from build_fixture_mission.sh (optional)
  TBLQ_FIXTURE_TABLE_DIR  directory with the fixture .tbl files (optional)
  TBLQ_MISSION_CONFIG_XML mission config.xml defining DATA_BYTE_ORDER (optional)

The expected byte images are written out by hand from the EDS definitions so a
matching encode/decode bug cannot hide in a round trip.
"""

import os
import shutil
import stat
import struct
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import EdsLib

from cfsinterface.cfefile import CfeFile
from cfsinterface.edsmission import EdsMission

STOCK = os.environ.get("TBLQ_MISSION", "basecamp")
STOCK_TABLE_DIR = os.environ.get("TBLQ_STOCK_TABLE_DIR")
FIXTURE = os.environ.get("TBLQ_FIXTURE_MISSION")
FIXTURE_TABLE_DIR = os.environ.get("TBLQ_FIXTURE_TABLE_DIR")
MISSION_CONFIG_XML = os.environ.get("TBLQ_MISSION_CONFIG_XML")

HDR_LEN = 128  # CFE_FS/Header (64) + CFE_TBL/File_Hdr (64), checked in test_header_sizes


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def data_byte_order(test):
    if not MISSION_CONFIG_XML:
        test.skipTest("TBLQ_MISSION_CONFIG_XML not set")
    for node in ET.parse(MISSION_CONFIG_XML).iter():
        if node.tag.endswith("Define") and node.get("name") == "DATA_BYTE_ORDER":
            return {"littleEndian": "<", "bigEndian": ">"}[node.get("value")]
    test.fail("DATA_BYTE_ORDER not defined")


class TableFileTestCase(unittest.TestCase):
    mission = STOCK

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tblq-")
        self.cfe_file = CfeFile(self.mission, "cpu1")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def tmp_file(self, name, content):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(content)
        return path

    def rows(self):
        return {name: value for name, value in self.cfe_file.tbl_data_array}

    def row_index(self, name):
        return [row[0] for row in self.cfe_file.tbl_data_array].index(name)

    def assert_read_error(self, content, table=CfeFile.TABLE_AUTO_KEY, contains=None):
        path = self.tmp_file("bad.tbl", content)
        err, _ = self.cfe_file.read(path, table)
        self.assertIsNotNone(err, f"accepted malformed file {content[:16].hex()}...")
        self.assertFalse(self.cfe_file.data_loaded)
        if contains:
            self.assertIn(contains, err)
        return err


@unittest.skipUnless(STOCK_TABLE_DIR, "TBLQ_STOCK_TABLE_DIR not set")
class StockTableFileTests(TableFileTestCase):
    def setUp(self):
        super().setUp()
        self.stock_path = os.path.join(STOCK_TABLE_DIR, "cfe_test_tbl.tbl")
        self.stock = read_bytes(self.stock_path)

    def test_selection_lists_native_tables(self):
        keys = list(self.cfe_file.topic_dict)
        self.assertEqual(keys[0], EdsMission.TOPIC_TBL_TITLE_KEY)
        self.assertEqual(keys[1], CfeFile.TABLE_AUTO_KEY)
        self.assertIn("CFE_TEST/Application/TestTable", keys)
        self.assertNotIn("CFE_TBL/TableService/General", keys)

    def test_header_sizes(self):
        eds = self.cfe_file.eds_mission
        self.assertEqual(eds.get_packed_size(CfeFile.FS_HDR_EDS_NAME) + eds.get_packed_size(CfeFile.TBL_HDR_EDS_NAME), HDR_LEN)

    def test_read_identifies_table_from_header(self):
        err, rows = self.cfe_file.read(self.stock_path, CfeFile.TABLE_AUTO_KEY)
        self.assertIsNone(err)
        self.assertTrue(self.cfe_file.native)
        self.assertEqual(self.cfe_file.table_info.Name, "CFE_TEST/Application/TestTable")
        values = self.rows()
        self.assertEqual(int(values["CFE_TEST.TestTable.Int1"]), 0xF007)
        self.assertEqual(int(values["CFE_TEST.TestTable.Int2"]), 0xBA11)
        self.assertEqual(str(values["TableHeader.TableName"]), "CFE_TEST.TestTable")
        # headers come first and are protected
        self.assertEqual(self.cfe_file.data_row_start, self.row_index("CFE_TEST.TestTable.Int1"))
        self.assertTrue(all(not n.startswith("CFE_TEST.") for n, _ in rows[: self.cfe_file.data_row_start]))

    def test_read_explicit_selection(self):
        err, _ = self.cfe_file.read(self.stock_path, "CFE_TEST/Application/TestTable")
        self.assertIsNone(err)

    def test_read_rejects_wrong_selection(self):
        err, _ = self.cfe_file.read(self.stock_path, "CFE_TEST/Application/Test1")
        self.assertIn("CFE_TEST.TestTable", err)
        self.assertFalse(self.cfe_file.data_loaded)

    def test_unmodified_round_trip_is_byte_identical(self):
        self.assertIsNone(self.cfe_file.read(self.stock_path, CfeFile.TABLE_AUTO_KEY)[0])
        out = os.path.join(self.tmp, "copy.tbl")
        self.assertIsNone(self.cfe_file.write_file(out))
        self.assertEqual(read_bytes(out), self.stock)

    def test_edit_and_save(self):
        bo = data_byte_order(self)
        path = self.tmp_file("edit.tbl", self.stock)
        os.chmod(path, 0o640)
        self.assertIsNone(self.cfe_file.read(path, CfeFile.TABLE_AUTO_KEY)[0])
        self.cfe_file.update_data_array(self.row_index("CFE_TEST.TestTable.Int1"), 1, "0x1234")
        self.cfe_file.update_data_array(self.row_index("CFE_TEST.TestTable.Int2"), 1, "65535")
        self.assertIsNone(self.cfe_file.write())
        written = read_bytes(path)
        self.assertEqual(written[:HDR_LEN], self.stock[:HDR_LEN])  # headers untouched
        self.assertEqual(written[HDR_LEN:], struct.pack(bo + "HH", 0x1234, 0xFFFF))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["edit.tbl"])  # no temporary files left
        reread = CfeFile(self.mission, "cpu1")
        self.assertIsNone(reread.read(path, CfeFile.TABLE_AUTO_KEY)[0])
        self.assertEqual(int(dict(reread.tbl_data_array)["CFE_TEST.TestTable.Int1"]), 0x1234)

    def test_invalid_edits_are_rejected(self):
        self.assertIsNone(self.cfe_file.read(self.stock_path, CfeFile.TABLE_AUTO_KEY)[0])
        row = self.row_index("CFE_TEST.TestTable.Int1")
        for bad in ("65536", "-1", "1.5", "abc", "", "0x10000", "1e3"):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    self.cfe_file.update_data_array(row, 1, bad)
        self.assertEqual(int(self.rows()["CFE_TEST.TestTable.Int1"]), 0xF007)
        # header rows are write protected
        with self.assertRaises(ValueError):
            self.cfe_file.update_data_array(0, 1, "0")
        out = os.path.join(self.tmp, "copy.tbl")
        self.assertIsNone(self.cfe_file.write_file(out))
        self.assertEqual(read_bytes(out), self.stock)

    def test_accepted_integer_forms(self):
        self.assertIsNone(self.cfe_file.read(self.stock_path, CfeFile.TABLE_AUTO_KEY)[0])
        row = self.row_index("CFE_TEST.TestTable.Int1")
        for text, value in (("0", 0), ("007", 7), ("0x00FF", 255), ("0b101", 5), (" 42 ", 42), ("65535", 65535)):
            with self.subTest(text=text):
                self.cfe_file.update_data_array(row, 1, text)
                self.assertEqual(int(self.rows()["CFE_TEST.TestTable.Int1"]), value)

    def test_truncated_and_malformed_files(self):
        for length in (0, 1, 63, 64, 100, HDR_LEN - 1, HDR_LEN, HDR_LEN + 1, len(self.stock) - 1):
            with self.subTest(length=length):
                self.assert_read_error(self.stock[:length])
        self.assert_read_error(self.stock + b"\0", contains="data bytes")

        bad = bytearray(self.stock)
        bad[0:4] = b"XXXX"  # ContentType
        self.assert_read_error(bytes(bad), contains="content type")

        fs_entry = EdsLib.DatabaseEntry(self.cfe_file.eds_mission.lib_db, CfeFile.FS_HDR_EDS_NAME)
        tbl_entry = EdsLib.DatabaseEntry(self.cfe_file.eds_mission.lib_db, CfeFile.TBL_HDR_EDS_NAME)
        fs_hdr = fs_entry(EdsLib.PackedObject(self.stock[:64]))
        tbl_hdr = tbl_entry(EdsLib.PackedObject(self.stock[64:HDR_LEN]))
        data = self.stock[HDR_LEN:]

        def image(fs=None, tbl=None, payload=data):
            f = fs_entry(fs_hdr)
            t = tbl_entry(tbl_hdr)
            for k, v in (fs or {}).items():
                f[k] = v
            for k, v in (tbl or {}).items():
                t[k] = v
            return bytes(EdsLib.PackedObject(f)) + bytes(EdsLib.PackedObject(t)) + payload

        self.assertEqual(image(), self.stock)  # the builder reproduces the original
        self.assert_read_error(image(fs={"SubType": "ES_ERLOG"}), contains="subtype")
        self.assert_read_error(image(tbl={"Offset": 2}), contains="Partial")
        self.assert_read_error(image(tbl={"NumBytes": 6}, payload=data + b"\0\0"), contains="does not match")
        self.assert_read_error(image(tbl={"NumBytes": 2}, payload=data[:2]))
        self.assert_read_error(image(tbl={"TableName": "NoDotInName"}), contains="APP.TABLE")
        self.assert_read_error(image(tbl={"TableName": "NO_SUCH_APP.TestTable"}), contains="NO_SUCH_APP")
        self.assert_read_error(image(tbl={"TableName": "CFE_TEST.NoSuchTable"}), contains="NoSuchTable")
        self.assert_read_error(image(tbl={"TableName": "CFE_TEST.CMD"}), contains="CFE_SB/Telecommand")
        # numeric instance suffix falls back to the base table name, as in cFE
        path = self.tmp_file("suffix.tbl", image(tbl={"TableName": "CFE_TEST.TestTable7"}))
        self.assertIsNone(self.cfe_file.read(path, CfeFile.TABLE_AUTO_KEY)[0])
        self.assertEqual(self.cfe_file.table_info.Name, "CFE_TEST/Application/TestTable")

    def test_missing_file(self):
        err, _ = self.cfe_file.read(os.path.join(self.tmp, "missing.tbl"), CfeFile.TABLE_AUTO_KEY)
        self.assertIsNotNone(err)
        err, _ = self.cfe_file.read(None, CfeFile.TABLE_AUTO_KEY)
        self.assertIsNotNone(err)

    def test_failed_write_keeps_original(self):
        path = self.tmp_file("keep.tbl", self.stock)
        self.assertIsNone(self.cfe_file.read(path, CfeFile.TABLE_AUTO_KEY)[0])
        self.cfe_file.update_data_array(self.row_index("CFE_TEST.TestTable.Int1"), 1, "1")
        err = self.cfe_file.write_file(os.path.join(self.tmp, "no_such_dir", "x.tbl"))
        self.assertIsNotNone(err)
        self.assertIsNotNone(self.cfe_file.write_file(None))
        self.assertEqual(read_bytes(path), self.stock)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["keep.tbl"])


    def test_save_through_symlink(self):
        real = self.tmp_file("real.tbl", self.stock)
        link = os.path.join(self.tmp, "link.tbl")
        os.symlink(real, link)
        self.assertIsNone(self.cfe_file.read(link, CfeFile.TABLE_AUTO_KEY)[0])
        self.cfe_file.update_data_array(self.row_index("CFE_TEST.TestTable.Int1"), 1, "1")
        self.assertIsNone(self.cfe_file.write())
        self.assertTrue(os.path.islink(link))  # the link is kept, its target is updated
        self.assertNotEqual(read_bytes(real), self.stock)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["link.tbl", "real.tbl"])

    def test_failure_during_replace_keeps_original(self):
        path = self.tmp_file("keep.tbl", self.stock)
        self.assertIsNone(self.cfe_file.read(path, CfeFile.TABLE_AUTO_KEY)[0])
        self.cfe_file.update_data_array(self.row_index("CFE_TEST.TestTable.Int1"), 1, "1")
        original_replace, original_fsync = os.replace, os.fsync

        def fail(*args):
            raise OSError("simulated failure")

        for name in ("replace", "fsync"):
            with self.subTest(failing=name):
                setattr(os, name, fail)
                try:
                    err = self.cfe_file.write()
                finally:
                    os.replace, os.fsync = original_replace, original_fsync
                self.assertIn("simulated failure", err)
                self.assertEqual(read_bytes(path), self.stock)
                self.assertEqual(sorted(os.listdir(self.tmp)), ["keep.tbl"])

    @unittest.skipIf(os.geteuid() == 0, "root can write read-only files")
    def test_read_only_file_is_not_replaced(self):
        path = self.tmp_file("ro.tbl", self.stock)
        os.chmod(path, 0o444)
        self.assertIsNone(self.cfe_file.read(path, CfeFile.TABLE_AUTO_KEY)[0])
        self.assertIsNotNone(self.cfe_file.write())
        self.assertEqual(read_bytes(path), self.stock)


class CompatibilityTests(unittest.TestCase):
    """The proxy telemetry convention keeps working, with or without native support"""

    def test_without_native_table_support(self):
        original = EdsMission.load_table_interface
        EdsMission.load_table_interface = lambda self: None
        try:
            cfe_file = CfeFile(STOCK, "cpu1")
        finally:
            EdsMission.load_table_interface = original
        self.assertFalse(cfe_file.eds_mission.has_native_tables())
        self.assertEqual(cfe_file.table_dict, {})
        self.assertNotIn(CfeFile.TABLE_AUTO_KEY, cfe_file.topic_dict)
        self.assertEqual(list(cfe_file.topic_dict)[0], EdsMission.TOPIC_TBL_TITLE_KEY)

    def test_proxy_topics_still_listed(self):
        original = EdsMission.get_topic_dict
        EdsMission.get_topic_dict = lambda self: {
            EdsMission.TOPIC_TBL_TITLE_KEY: EdsMission.NULL_ID,
            "APP/Application/TBL_PROXY_TLM": 300,
        }
        try:
            cfe_file = CfeFile(STOCK, "cpu1")
        finally:
            EdsMission.get_topic_dict = original
        self.assertEqual(cfe_file.topic_dict["APP/Application/TBL_PROXY_TLM"], 300)
        self.assertIn(CfeFile.TABLE_AUTO_KEY, cfe_file.topic_dict)
        self.assertFalse(cfe_file.is_native_selection("APP/Application/TBL_PROXY_TLM"))
        self.assertEqual(cfe_file.data_row_start, CfeFile.PROXY_DATA_ROW_START)


@unittest.skipUnless(FIXTURE and FIXTURE_TABLE_DIR, "fixture mission not configured")
class FixtureTableFileTests(TableFileTestCase):
    mission = FIXTURE

    def fixture(self, name):
        return os.path.join(FIXTURE_TABLE_DIR, name)

    def test_mixed_field_table_edit(self):
        bo = data_byte_order(self)
        original = read_bytes(self.fixture("tblq_a_config.tbl"))
        path = self.tmp_file("config.tbl", original)
        self.assertIsNone(self.cfe_file.read(path, "TBLQ_A/Application/Config")[0])
        self.assertEqual(self.cfe_file.table_info.Name, "TBLQ_A/Application/Config")
        edits = {
            "TBLQ_A.Config.Enable": "0",
            "TBLQ_A.Config.Period": "4000000000",
            "TBLQ_A.Config.Offset": "-32768",
            "TBLQ_A.Config.Gain": "-0.25",
            "TBLQ_A.Config.OpMode": "IDLE",
            "TBLQ_A.Config.Name": "ABCDEFGH",
            "TBLQ_A.Config.Values[2]": "0xBEEF",
        }
        for name, value in edits.items():
            self.cfe_file.update_data_array(self.row_index(name), 1, value)
        self.assertIsNone(self.cfe_file.write())
        expected = (
            struct.pack(bo + "B", 0)
            + struct.pack(bo + "I", 4000000000)
            + struct.pack(bo + "h", -32768)
            + struct.pack(bo + "f", -0.25)
            + struct.pack(">H", 1)  # enumeration without byteOrder: big endian
            + b"ABCDEFGH"
            + struct.pack(bo + "3H", 0x0102, 0x0304, 0xBEEF)
        )
        self.assertEqual(read_bytes(path), original[:HDR_LEN] + expected)

    def test_mixed_field_validation(self):
        self.assertIsNone(self.cfe_file.read(self.fixture("tblq_a_config.tbl"), "TBLQ_A/Application/Config")[0])
        cases = {
            "TBLQ_A.Config.Enable": ("256", "-1"),
            "TBLQ_A.Config.Period": ("4294967296", "-1"),
            "TBLQ_A.Config.Offset": ("32768", "-32769"),
            "TBLQ_A.Config.Gain": ("1e39", "nan", "inf", "x"),
            "TBLQ_A.Config.OpMode": ("BOGUS", "idle", "7", "-1"),
            "TBLQ_A.Config.Name": ("ABCDEFGHI", "café", "tab\there"),
            "TBLQ_A.Config.Values[0]": ("65536",),
        }
        before = dict((k, str(v)) for k, v in self.cfe_file.tbl_data_array)
        for name, values in cases.items():
            for value in values:
                with self.subTest(field=name, value=value):
                    with self.assertRaises(ValueError):
                        self.cfe_file.update_data_array(self.row_index(name), 1, value)
        self.assertEqual(dict((k, str(v)) for k, v in self.cfe_file.tbl_data_array), before)
        # enumeration by numeric value
        self.cfe_file.update_data_array(self.row_index("TBLQ_A.Config.OpMode"), 1, "0")
        self.assertEqual(str(self.rows()["TBLQ_A.Config.OpMode"]), "OFF")
        # strings keep surrounding spaces and may be emptied; numbers are trimmed
        name_row = self.row_index("TBLQ_A.Config.Name")
        self.cfe_file.update_data_array(name_row, 1, " A B ")
        self.assertEqual(str(self.rows()["TBLQ_A.Config.Name"]), " A B ")
        self.cfe_file.update_data_array(name_row, 1, "")
        self.assertEqual(str(self.rows()["TBLQ_A.Config.Name"]), "")
        self.cfe_file.update_data_array(self.row_index("TBLQ_A.Config.Enable"), 1, " 7 ")
        self.assertEqual(int(self.rows()["TBLQ_A.Config.Enable"]), 7)
        for blank in ("", "   "):
            with self.assertRaises(ValueError):
                self.cfe_file.update_data_array(self.row_index("TBLQ_A.Config.Enable"), 1, blank)
            with self.assertRaises(ValueError):
                self.cfe_file.update_data_array(self.row_index("TBLQ_A.Config.OpMode"), 1, blank)

    def test_ambiguous_header_name_needs_selection(self):
        # TBLQ_A declares a Config table in two components, so "TBLQ_A.Config" in the
        # file header cannot identify the definition on its own
        err = self.assert_read_error(read_bytes(self.fixture("tblq_a_config.tbl")), contains="ambiguous")
        self.assertIn("TBLQ_A/Aux/Config", err)
        err, _ = self.cfe_file.read(self.fixture("tblq_a_config.tbl"), "TBLQ_A/Application/Config")
        self.assertIsNone(err)
        # the other candidate has a different layout and does not fit the data
        err, _ = self.cfe_file.read(self.fixture("tblq_a_config.tbl"), "TBLQ_A/Aux/Config")
        self.assertIsNotNone(err)
        self.assertFalse(self.cfe_file.data_loaded)

    def test_other_fixture_tables_round_trip(self):
        for filename, name in (("tblq_a_limits.tbl", "TBLQ_A/Application/Limits"), ("tblq_b_config.tbl", "TBLQ_B/Application/Config")):
            with self.subTest(file=filename):
                original = read_bytes(self.fixture(filename))
                err, _ = self.cfe_file.read(self.fixture(filename), CfeFile.TABLE_AUTO_KEY)
                self.assertIsNone(err)
                self.assertEqual(self.cfe_file.table_info.Name, name)
                out = os.path.join(self.tmp, filename)
                self.assertIsNone(self.cfe_file.write_file(out))
                self.assertEqual(read_bytes(out), original)

    def test_uint64_limits(self):
        bo = data_byte_order(self)
        path = self.tmp_file("b.tbl", read_bytes(self.fixture("tblq_b_config.tbl")))
        self.assertIsNone(self.cfe_file.read(path, CfeFile.TABLE_AUTO_KEY)[0])
        row = self.row_index("TBLQ_B.Config.Seed")
        with self.assertRaises(ValueError):
            self.cfe_file.update_data_array(row, 1, str(2**64))
        self.cfe_file.update_data_array(row, 1, str(2**64 - 1))
        self.assertIsNone(self.cfe_file.write())
        self.assertEqual(read_bytes(path)[HDR_LEN:], struct.pack(bo + "QB", 2**64 - 1, 0xEE))

    def test_boolean_signed_and_uint64_fields(self):
        bo = data_byte_order(self)
        path = self.tmp_file("mix.tbl", read_bytes(self.fixture("tblq_mix_config.tbl")))
        self.assertIsNone(self.cfe_file.read(path, CfeFile.TABLE_AUTO_KEY)[0])
        self.assertEqual(self.cfe_file.table_info.Name, "TBLQ_MIX/Application/Config")
        armed = self.row_index("TBLQ_MIX.Config.Armed")
        for text, value in (("0", "False"), ("TRUE", "True"), ("false", "False"), ("1", "True")):
            self.cfe_file.update_data_array(armed, 1, text)
            self.assertEqual(str(self.rows()["TBLQ_MIX.Config.Armed"]), value)
        for bad in ("2", "-1", "yes", ""):
            with self.subTest(armed=bad):
                with self.assertRaises(ValueError):
                    self.cfe_file.update_data_array(armed, 1, bad)
        a = self.row_index("TBLQ_MIX.Config.Item.A")
        for bad in ("128", "-129"):
            with self.assertRaises(ValueError):
                self.cfe_file.update_data_array(a, 1, bad)
        self.cfe_file.update_data_array(a, 1, "127")
        total = self.row_index("TBLQ_MIX.Config.Total")
        for bad in (str(2**64), "-1"):
            with self.assertRaises(ValueError):
                self.cfe_file.update_data_array(total, 1, bad)
        self.cfe_file.update_data_array(total, 1, str(2**63))
        self.cfe_file.update_data_array(armed, 1, "0")
        self.assertIsNone(self.cfe_file.write())
        self.assertEqual(read_bytes(path)[HDR_LEN:], b"\x00" + struct.pack(bo + "bHQ", 127, 0xFFFF, 2**63))

    def test_float_limits(self):
        bo = data_byte_order(self)
        path = self.tmp_file("cfg.tbl", read_bytes(self.fixture("tblq_a_config.tbl")))
        self.assertIsNone(self.cfe_file.read(path, "TBLQ_A/Application/Config")[0])
        gain = self.row_index("TBLQ_A.Config.Gain")
        float32_max = struct.unpack("<f", b"\xff\xff\x7f\x7f")[0]
        for text in (repr(float32_max), "-0.0", "1e-45"):
            with self.subTest(gain=text):
                self.cfe_file.update_data_array(gain, 1, text)
        for bad in ("3.5e38", "-3.5e38", "inf", "-inf", "nan", "1e400"):
            with self.subTest(gain=bad):
                with self.assertRaises(ValueError):
                    self.cfe_file.update_data_array(gain, 1, bad)
        self.cfe_file.update_data_array(gain, 1, repr(float32_max))
        self.assertIsNone(self.cfe_file.write())
        self.assertEqual(read_bytes(path)[HDR_LEN + 7 : HDR_LEN + 11], struct.pack(bo + "f", float32_max))

    def test_string_boundaries(self):
        path = self.tmp_file("cfg.tbl", read_bytes(self.fixture("tblq_a_config.tbl")))
        original = read_bytes(path)
        self.assertIsNone(self.cfe_file.read(path, "TBLQ_A/Application/Config")[0])
        name = self.row_index("TBLQ_A.Config.Name")
        before = [(k, str(v)) for k, v in self.cfe_file.tbl_data_array]
        # Label is an 8 character string: control characters, DEL, NUL, non-ASCII and
        # anything longer than 8 characters are refused without touching the table
        for bad in ("ABCDEFGHI", "x\ny", "x\ry", "\x7f", "a\x00b", "\x01", "\x1b[0m", "ABCDEFG\x7f", "é"):
            with self.subTest(name=repr(bad)):
                with self.assertRaises(ValueError):
                    self.cfe_file.update_data_array(name, 1, bad)
        self.assertEqual([(k, str(v)) for k, v in self.cfe_file.tbl_data_array], before)
        self.assertIsNone(self.cfe_file.write())
        self.assertEqual(read_bytes(path), original)
        # The full length, only spaces and empty are stored exactly
        for text in ("ABCDEFGH", "        ", ""):
            with self.subTest(name=repr(text)):
                self.cfe_file.update_data_array(name, 1, text)
                self.assertIsNone(self.cfe_file.write())
                self.assertEqual(read_bytes(path)[HDR_LEN + 13 : HDR_LEN + 21], text.encode().ljust(8, b"\x00"))
                reread = CfeFile(self.mission, "cpu1")
                self.assertIsNone(reread.read(path, "TBLQ_A/Application/Config")[0])
                self.assertEqual(str(dict(reread.tbl_data_array)["TBLQ_A.Config.Name"]), text)

    def test_integer_bounds_are_stored(self):
        bo = data_byte_order(self)
        path = self.tmp_file("cfg.tbl", read_bytes(self.fixture("tblq_a_config.tbl")))
        original = read_bytes(path)[HDR_LEN:]
        self.assertIsNone(self.cfe_file.read(path, "TBLQ_A/Application/Config")[0])
        for lo_hi in ((0, 0, -32768, "OFF", 0), (255, 2**32 - 1, 32767, "ACTIVE", 65535)):
            enable, period, offset, mode, sample = lo_hi
            with self.subTest(bounds=lo_hi):
                for field, text in (("Enable", enable), ("Period", period), ("Offset", offset), ("OpMode", mode),
                                    ("Values[0]", sample), ("Values[1]", sample), ("Values[2]", sample)):
                    self.cfe_file.update_data_array(self.row_index("TBLQ_A.Config." + field), 1, str(text))
                self.assertIsNone(self.cfe_file.write())
                # Mode has no byteOrder of its own and is big endian; Gain and Name are unchanged
                expected = (struct.pack(bo + "BIh", enable, period, offset) + original[7:11]
                            + struct.pack(">H", {"OFF": 0, "ACTIVE": 2}[mode]) + original[13:21]
                            + struct.pack(bo + "HHH", sample, sample, sample))
                self.assertEqual(read_bytes(path)[HDR_LEN:], expected)

    def test_unfaithful_encoding_is_not_saved(self):
        """
        Values that would not survive encoding are refused and the file is left
        untouched. A lossy encoding is simulated by altering the encoded data
        before it is decoded again for the check.
        """
        path = self.tmp_file("cfg.tbl", read_bytes(self.fixture("tblq_a_config.tbl")))
        original = read_bytes(path)
        self.assertIsNone(self.cfe_file.read(path, "TBLQ_A/Application/Config")[0])
        self.cfe_file.update_data_array(self.row_index("TBLQ_A.Config.Enable"), 1, "7")
        packed_object = EdsLib.PackedObject

        def lossy(value, *args):
            if isinstance(value, (bytes, bytearray)):
                value = bytes([value[0] ^ 0xFF]) + bytes(value[1:])
            return packed_object(value, *args)

        with mock.patch.object(EdsLib, "PackedObject", lossy):
            err = self.cfe_file.write()
        self.assertIn("without changing its values", err)
        self.assertEqual(read_bytes(path), original)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["cfg.tbl"])
        # without the simulated loss the same edit is saved
        self.assertIsNone(self.cfe_file.write())
        self.assertEqual(read_bytes(path)[HDR_LEN], 7)
