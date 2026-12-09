# CFE_MissionLib table query tests

Tests for looking up tables (EDS `CFE_TBL/Table` required interfaces) through
the `CFE_MissionLib` Python module. See nasa/cFS#950.

## API

```python
import EdsLib, CFE_MissionLib

eds_db = EdsLib.Database("basecamp")
mission_db = CFE_MissionLib.Database("basecamp", eds_db)
tables = mission_db.Interface("CFE_TBL/Table")

info = tables.Table("CFE_TEST", "TestTable")          # application, table
info = tables.Table("CFE_TEST/Application/TestTable") # fully qualified
for t in tables.Tables():                             # or tables.Tables("CFE_TEST")
    print(t.Name, t.EdsId)

entry = EdsLib.DatabaseEntry(eds_db, info.EdsId)      # concrete table data type
data = entry(EdsLib.PackedObject(packed_bytes))
```

`Table()` and `Tables()` return `CFE_MissionLib.TableInfo` values with the
fields `Name`, `AppName`, `ComponentName`, `TableName`, `IntfEdsId` and `EdsId`.
`Tables()` is sorted by `Name`.

Errors:

| Condition | Exception |
|---|---|
| Unknown application or table | `LookupError` |
| Same table name in several components of one application | `ValueError` (lists the fully qualified names) |
| Empty, malformed, non-ASCII or NUL-containing name | `ValueError` |
| Named interface is not of the queried type (for example `CMD`) | `TypeError` |
| Interface maps no concrete data type (for example `CFE_TBL/TableService/General`) | `ValueError` |
| `Table()`/`Tables()` on any interface other than `CFE_TBL/Table` (software bus or mission-defined) | `TypeError` |

Tables never get software bus topic IDs, so `Topic()` and iteration over the
table interface do not list them.

## Running

Build the stock mission, then run the tests with the variables from
`gnd-sys/app/setvars.sh`:

```sh
cd cFS && make native_eds.prep && make native_eds.install
export LD_LIBRARY_PATH=$PWD/build-native_eds/exe/lib
export PYTHONPATH=$PWD/build-native_eds/exe/lib/python
export TBLQ_STOCK_TABLE_DIR=$PWD/build-native_eds/exe/cpu1/cf
python3 tools/eds/cfecfs/missionlib/python/test/test_table_query.py
```

The fixture tests need a second mission built from a copy of the tree with
the packages in `fixtures/tblq_fixture` added. The source tree is not modified:

```sh
tools/eds/cfecfs/missionlib/python/test/build_fixture_mission.sh .. /tmp/tblq
export LD_LIBRARY_PATH=$LD_LIBRARY_PATH:/tmp/tblq/src/cFS/build-native_eds/exe/lib
export TBLQ_FIXTURE_MISSION=tblqtest
export TBLQ_FIXTURE_TABLE_DIR=/tmp/tblq/src/cFS/build-native_eds/exe/cpu1/cf
export TBLQ_MISSION_CONFIG_XML=$PWD/basecamp_defs/eds/config.xml
python3 tools/eds/cfecfs/missionlib/python/test/test_table_query.py
```

Tests whose inputs are not set are reported as skipped.
