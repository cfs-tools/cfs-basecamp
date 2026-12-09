/*
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *    http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

/******************************************************************************
** File:  cfe_missionlib_python_table.c
**
** Purpose:
**   Table discovery on non-software-bus declared interfaces (e.g. CFE_TBL/Table)
**
**   Software bus interfaces are discovered through topic IDs.  Table interfaces
**   are never assigned topic IDs, so they are located directly in the EdsLib
**   interface database instead: a "table" is a component interface whose type
**   is the declared interface, and whose generic argument type is mapped to a
**   single concrete data type by that component interface.
**
**   Only public EdsLib and MissionLib APIs are used.  No topic IDs are consumed
**   and the generated databases are not modified.
**
******************************************************************************/

#include "cfe_missionlib_python_internal.h"
#include "edslib_datatypedb.h"
#include "edslib_global.h"

/*
 * Upper bounds on the commands per declared interface and arguments per command
 * that are considered when resolving a table data type.  CFE_TBL/Table has two
 * commands (load, dump) with one argument each.  Exceeding these limits is
 * reported as an error rather than silently ignored.
 */
#define CFE_MISSIONLIB_PYTHON_TABLE_MAX_COMMANDS  16
#define CFE_MISSIONLIB_PYTHON_TABLE_MAX_ARGUMENTS 16

/* Values for CFE_MissionLib_Python_Interface_t::TopicRoutedState */
#define CFE_MISSIONLIB_PYTHON_TOPICROUTED_UNKNOWN 0
#define CFE_MISSIONLIB_PYTHON_TOPICROUTED_NO      1
#define CFE_MISSIONLIB_PYTHON_TOPICROUTED_YES     2

static PyStructSequence_Field CFE_MissionLib_Python_TableInfo_Fields[] = {
    { "Name",          "Fully qualified table interface name: PACKAGE/COMPONENT/INTERFACE"     },
    { "AppName",       "EDS package (application) name"                                        },
    { "ComponentName", "EDS component name"                                                    },
    { "TableName",     "Table interface name, local to the component"                          },
    { "IntfEdsId",     "EdsId of the component interface"                                      },
    { "EdsId",         "EdsId of the concrete table data type (use with EdsLib.DatabaseEntry)" },
    { NULL,            NULL                                                                    }
};

static PyStructSequence_Desc CFE_MissionLib_Python_TableInfo_Desc = {
    CFE_MISSIONLIB_PYTHON_ENTITY_NAME("TableInfo"),
    PyDoc_STR("Table registered through an EDS required interface"),
    CFE_MissionLib_Python_TableInfo_Fields,
    6
};

PyTypeObject CFE_MissionLib_Python_TableInfoType;

int CFE_MissionLib_Python_TableInfo_InitType(void)
{
    /* Static struct sequence types must only be initialized once per process */
    if (CFE_MissionLib_Python_TableInfoType.tp_name != NULL)
    {
        return 0;
    }

    return PyStructSequence_InitType2(&CFE_MissionLib_Python_TableInfoType, &CFE_MissionLib_Python_TableInfo_Desc);
}

/*
 * Validate a name argument and return its contents.
 *
 * EdsLib names are plain ASCII.  Empty strings, embedded NUL characters and
 * non-ASCII characters are rejected rather than passed to C string APIs.
 * If AllowSlash is false the name must also not contain a '/' separator.
 *
 * The returned pointer is owned by the argument object and remains valid
 * for as long as that object is alive.  Returns NULL with an exception set
 * on failure.
 */
static const char *CFE_MissionLib_Python_Table_GetName(PyObject *Arg, const char *What, bool AllowSlash)
{
    const char *Name;
    Py_ssize_t  Len;
    Py_ssize_t  i;

    if (!PyUnicode_Check(Arg))
    {
        PyErr_Format(PyExc_TypeError, "%s must be a str, not %.100s", What, Py_TYPE(Arg)->tp_name);
        return NULL;
    }

    Name = PyUnicode_AsUTF8AndSize(Arg, &Len);
    if (Name == NULL)
    {
        return NULL;
    }

    if (Len == 0)
    {
        PyErr_Format(PyExc_ValueError, "%s must not be empty", What);
        return NULL;
    }

    for (i = 0; i < Len; ++i)
    {
        if (Name[i] == 0 || (unsigned char)Name[i] > 0x7F || (!AllowSlash && Name[i] == '/'))
        {
            PyErr_Format(PyExc_ValueError,
                         "%s must be ASCII without NUL%s characters: %R",
                         What,
                         AllowSlash ? "" : " or '/'",
                         Arg);
            return NULL;
        }
    }

    return Name;
}

/*
 * Check that a fully qualified name has exactly three non-empty parts:
 * PACKAGE/COMPONENT/INTERFACE
 */
static bool CFE_MissionLib_Python_Table_IsWellFormedFullName(const char *Name)
{
    const char *Part;
    const char *Sep;
    int         NumParts;

    NumParts = 0;
    Part     = Name;
    while (true)
    {
        Sep = strchr(Part, '/');
        if (Sep == Part || *Part == 0)
        {
            /* empty part */
            return false;
        }

        ++NumParts;
        if (Sep == NULL)
        {
            break;
        }

        Part = Sep + 1;
    }

    return (NumParts == 3);
}

/*
 * Table()/Tables() are refused on interfaces used by any software bus topic;
 * those must be accessed through Topic().  The answer is cached per interface.
 */
static bool CFE_MissionLib_Python_Table_CheckInterface(CFE_MissionLib_Python_Interface_t *IntfObj)
{
    const CFE_MissionLib_SoftwareBus_Interface_t *IntfDb;
    CFE_MissionLib_TopicInfo_t                    TopicInfo;
    EdsLib_IntfDB_InterfaceInfo_t                 IntfInfo;
    uint16_t                                      NumTopics;
    uint16_t                                      TopicId;

    if (IntfObj->TopicRoutedState == CFE_MISSIONLIB_PYTHON_TOPICROUTED_UNKNOWN)
    {
        IntfObj->TopicRoutedState = CFE_MISSIONLIB_PYTHON_TOPICROUTED_NO;

        IntfDb    = IntfObj->DbObj->IntfDb;
        NumTopics = CFE_MissionLib_GetNumTopics(IntfDb);
        for (TopicId = 1; TopicId < NumTopics; ++TopicId)
        {
            if (CFE_MissionLib_GetTopicInfo(IntfDb, TopicId, &TopicInfo) == CFE_MISSIONLIB_SUCCESS
                && EdsLib_IntfDB_GetComponentInterfaceInfo(CFE_MissionLib_GetParent(IntfDb),
                                                           TopicInfo.ParentIntfId,
                                                           &IntfInfo)
                       == EDSLIB_SUCCESS
                && EdsLib_Is_Match(IntfInfo.IntfTypeEdsId, IntfObj->DeclEdsId))
            {
                IntfObj->TopicRoutedState = CFE_MISSIONLIB_PYTHON_TOPICROUTED_YES;
                break;
            }
        }
    }

    if (IntfObj->TopicRoutedState == CFE_MISSIONLIB_PYTHON_TOPICROUTED_YES)
    {
        PyErr_Format(PyExc_TypeError,
                     "Interface %R is routed through software bus topics; use Topic() instead of Table()",
                     IntfObj->IntfName);
        return false;
    }

    return true;
}

/*
 * Resolve the concrete data type carried by a component interface.
 *
 * All arguments of all commands on the declared interface are mapped through the
 * generic type map of the component interface.  They must all resolve to one
 * and the same concrete data type (for CFE_TBL/Table both "load" and "dump" carry
 * the TableDataType generic).  Command names are not hardcoded.
 */
static int32_t CFE_MissionLib_Python_Table_ResolveDataType(const EdsLib_DatabaseObject_t *GD,
                                                           EdsLib_Id_t                    DeclEdsId,
                                                           EdsLib_Id_t                    CompIntfEdsId,
                                                           EdsLib_Id_t                   *DataEdsIdOut)
{
    EdsLib_Id_t                  CmdIds[CFE_MISSIONLIB_PYTHON_TABLE_MAX_COMMANDS];
    EdsLib_Id_t                  ArgIds[CFE_MISSIONLIB_PYTHON_TABLE_MAX_ARGUMENTS];
    EdsLib_IntfDB_CommandInfo_t  CmdInfo;
    EdsLib_DataTypeDB_TypeInfo_t TypeInfo;
    EdsLib_Id_t                  DataEdsId;
    int32_t                      Status;
    size_t                       i;
    size_t                       j;

    *DataEdsIdOut = EDSLIB_ID_INVALID;
    DataEdsId     = EDSLIB_ID_INVALID;

    /* FindAllCommands does not report the count, so pre-fill with an invalid marker */
    for (i = 0; i < CFE_MISSIONLIB_PYTHON_TABLE_MAX_COMMANDS; ++i)
    {
        CmdIds[i] = EDSLIB_ID_INVALID;
    }

    Status = EdsLib_IntfDB_FindAllCommands(GD, DeclEdsId, CmdIds, CFE_MISSIONLIB_PYTHON_TABLE_MAX_COMMANDS);
    if (Status != EDSLIB_SUCCESS)
    {
        return Status;
    }

    for (i = 0; i < CFE_MISSIONLIB_PYTHON_TABLE_MAX_COMMANDS && EdsLib_Is_Valid(CmdIds[i]); ++i)
    {
        Status = EdsLib_IntfDB_GetCommandInfo(GD, CmdIds[i], &CmdInfo);
        if (Status != EDSLIB_SUCCESS)
        {
            return Status;
        }

        if (CmdInfo.ArgumentCount > CFE_MISSIONLIB_PYTHON_TABLE_MAX_ARGUMENTS)
        {
            return EDSLIB_BUFFER_SIZE_ERROR;
        }

        if (CmdInfo.ArgumentCount > 0)
        {
            Status = EdsLib_IntfDB_FindAllArgumentTypes(GD, CmdIds[i], CompIntfEdsId, ArgIds, CmdInfo.ArgumentCount);
            if (Status != EDSLIB_SUCCESS)
            {
                return Status;
            }
        }

        for (j = 0; j < CmdInfo.ArgumentCount; ++j)
        {
            if (!EdsLib_Is_Valid(DataEdsId))
            {
                DataEdsId = ArgIds[j];
            }
            else if (!EdsLib_Is_Match(DataEdsId, ArgIds[j]))
            {
                /* Commands disagree on the data type - not a single table type */
                return EDSLIB_NO_MATCHING_VALUE;
            }
        }
    }

    if (!EdsLib_Is_Valid(DataEdsId))
    {
        return EDSLIB_NO_MATCHING_VALUE;
    }

    /* Confirm the result refers to a real entry in the data type database */
    Status = EdsLib_DataTypeDB_GetTypeInfo(GD, DataEdsId, &TypeInfo);
    if (Status == EDSLIB_SUCCESS)
    {
        *DataEdsIdOut = DataEdsId;
    }

    return Status;
}

/*
 * Get the full name of an EdsLib interface entity for use in messages.
 * EdsLib_IntfDB_GetFullName() can return success on an exactly-full buffer
 * after truncating, so truncation is detected here explicitly.
 */
static PyObject *CFE_MissionLib_Python_Table_GetEntityName(const EdsLib_DatabaseObject_t *GD, EdsLib_Id_t EdsId)
{
    char Buffer[256];

    if (EdsLib_IntfDB_GetFullName(GD, EdsId, Buffer, sizeof(Buffer)) != EDSLIB_SUCCESS
        || strlen(Buffer) >= (sizeof(Buffer) - 1))
    {
        return PyUnicode_FromFormat("<EdsId 0x%lx>", (unsigned long)EdsId);
    }

    return PyUnicode_FromString(Buffer);
}

/*
 * Raise TypeError for a component interface that is not of the queried type
 */
static void CFE_MissionLib_Python_Table_RaiseWrongType(CFE_MissionLib_Python_Interface_t *IntfObj,
                                                       const EdsLib_DatabaseObject_t     *GD,
                                                       EdsLib_Id_t                        CompIntfEdsId,
                                                       EdsLib_Id_t                        IntfTypeEdsId)
{
    PyObject *Name     = CFE_MissionLib_Python_Table_GetEntityName(GD, CompIntfEdsId);
    PyObject *TypeName = CFE_MissionLib_Python_Table_GetEntityName(GD, IntfTypeEdsId);

    if (Name != NULL && TypeName != NULL)
    {
        PyErr_Format(PyExc_TypeError, "Interface %R is of type %R, not %R", Name, TypeName, IntfObj->IntfName);
    }

    Py_XDECREF(Name);
    Py_XDECREF(TypeName);
}

/*
 * Build a TableInfo object for a component interface of the queried type.
 * Returns a new reference, or NULL with an exception set.
 *
 * If the component interface maps no concrete type for the generic (it is the
 * provider side, or the mapping is missing) and SkipUnmapped is true, then
 * Py_None is returned (new reference) with no exception set.  Any other failure
 * indicates an inconsistent database and is always raised.
 */
static PyObject *CFE_MissionLib_Python_Table_MakeInfo(CFE_MissionLib_Python_Interface_t *IntfObj,
                                                      EdsLib_Id_t                        CompIntfEdsId,
                                                      bool                               SkipUnmapped)
{
    const EdsLib_DatabaseObject_t *GD;
    EdsLib_IntfDB_InterfaceInfo_t  IntfInfo;
    EdsLib_IntfDB_ComponentInfo_t  CompInfo;
    EdsLib_Id_t                    DataEdsId;
    const char                    *AppName;
    PyObject                      *Name;
    PyObject                      *Result;
    int32_t                        Status;

    GD = CFE_MissionLib_GetParent(IntfObj->DbObj->IntfDb);

    Status = CFE_MissionLib_Python_Table_ResolveDataType(GD, IntfObj->DeclEdsId, CompIntfEdsId, &DataEdsId);
    if (Status != EDSLIB_SUCCESS)
    {
        if (SkipUnmapped && Status == EDSLIB_TYPE_MAP_FAILED)
        {
            Py_RETURN_NONE;
        }

        Name = CFE_MissionLib_Python_Table_GetEntityName(GD, CompIntfEdsId);
        if (Name != NULL)
        {
            PyErr_Format(PyExc_ValueError,
                         "Interface %R does not map the generic data type of %R "
                         "to a single concrete type (EdsLib status %d)",
                         Name,
                         IntfObj->IntfName,
                         (int)Status);
            Py_DECREF(Name);
        }
        return NULL;
    }

    /* The app index field of an EdsId is 7 bits wide, so it always fits in uint8_t */
    AppName = EdsLib_GetPackageNameOrNull(GD, (uint8_t)EdsLib_Get_AppIdx(CompIntfEdsId));
    if (AppName == NULL || EdsLib_IntfDB_GetComponentInterfaceInfo(GD, CompIntfEdsId, &IntfInfo) != EDSLIB_SUCCESS
        || IntfInfo.InterfaceName == NULL
        || EdsLib_IntfDB_GetComponentInfo(GD, IntfInfo.ParentCompEdsId, &CompInfo) != EDSLIB_SUCCESS
        || CompInfo.ComponentName == NULL)
    {
        PyErr_Format(PyExc_RuntimeError,
                     "Incomplete interface database entry for EdsId 0x%lx",
                     (unsigned long)CompIntfEdsId);
        return NULL;
    }

    Name = PyUnicode_FromFormat("%s/%s/%s", AppName, CompInfo.ComponentName, IntfInfo.InterfaceName);
    if (Name == NULL)
    {
        return NULL;
    }

    /* A struct sequence type is constructed from a sequence of its field values */
    Result = PyObject_CallFunction((PyObject *)&CFE_MissionLib_Python_TableInfoType,
                                   "((Ossskk))",
                                   Name,
                                   AppName,
                                   CompInfo.ComponentName,
                                   IntfInfo.InterfaceName,
                                   (unsigned long)CompIntfEdsId,
                                   (unsigned long)DataEdsId);
    Py_DECREF(Name);
    return Result;
}

/*
 * Find the package index of an application name argument.
 * Returns false with an exception set on failure.
 */
static bool
CFE_MissionLib_Python_Table_FindApp(const EdsLib_DatabaseObject_t *GD, PyObject *AppNameObj, uint8_t *AppIdx)
{
    const char *AppName;

    AppName = CFE_MissionLib_Python_Table_GetName(AppNameObj, "Application name", false);
    if (AppName == NULL)
    {
        return false;
    }

    if (EdsLib_FindPackageIdxByName(GD, AppName, AppIdx) != EDSLIB_SUCCESS)
    {
        PyErr_Format(PyExc_LookupError, "No EDS application (package) named %R", AppNameObj);
        return false;
    }

    /* Interface EdsIds cannot address packages beyond this index; they would alias other packages */
    if (*AppIdx > EDSLIB_ID_MASK_APP)
    {
        PyErr_Format(PyExc_RuntimeError,
                     "EDS package %R has index %d, beyond the EdsId range",
                     AppNameObj,
                     (int)*AppIdx);
        return false;
    }

    return true;
}

/*
 * Append the EdsIds (as Python ints) of the component interfaces of the queried
 * type in one package to Matches.  When LocalName is not NULL only interfaces
 * with that name are considered, and *WrongTypeIntf receives a same-named
 * interface of another type, if any.
 *
 * Every interface index of the package is visited.  Only component interfaces
 * are accepted by EdsLib_IntfDB_GetComponentInterfaceInfo(), so declared
 * interfaces, components and commands are skipped, and the result does not
 * depend on how the generator orders the indices.
 *
 * Returns 0 on success, -1 with an exception set on failure.
 */
static int CFE_MissionLib_Python_Table_FindInterfaces(CFE_MissionLib_Python_Interface_t *IntfObj,
                                                      uint8_t                            AppIdx,
                                                      const char                        *LocalName,
                                                      PyObject                          *Matches,
                                                      EdsLib_Id_t                       *WrongTypeIntf)
{
    const EdsLib_DatabaseObject_t *GD;
    EdsLib_IntfDB_InterfaceInfo_t  IntfInfo;
    EdsLib_Id_t                    CompIntfEdsId;
    PyObject                      *Id;
    uint16_t                       SubIndex;
    int                            Status;

    GD = CFE_MissionLib_GetParent(IntfObj->DbObj->IntfDb);

    for (SubIndex = 1; SubIndex <= EDSLIB_ID_MASK_INDEX; ++SubIndex)
    {
        CompIntfEdsId = EDSLIB_INTF_ID(AppIdx, SubIndex);

        if (EdsLib_IntfDB_GetComponentInterfaceInfo(GD, CompIntfEdsId, &IntfInfo) != EDSLIB_SUCCESS
            || (LocalName != NULL
                && (IntfInfo.InterfaceName == NULL || strcmp(IntfInfo.InterfaceName, LocalName) != 0)))
        {
            continue;
        }

        if (!EdsLib_Is_Match(IntfInfo.IntfTypeEdsId, IntfObj->DeclEdsId))
        {
            if (WrongTypeIntf != NULL)
            {
                *WrongTypeIntf = CompIntfEdsId;
            }
            continue;
        }

        Id = PyLong_FromUnsignedLong(CompIntfEdsId);
        if (Id == NULL)
        {
            return -1;
        }

        Status = PyList_Append(Matches, Id);
        Py_DECREF(Id);
        if (Status < 0)
        {
            return -1;
        }
    }

    return 0;
}

/*
 * Look up a single table by application (EDS package) name and table interface name.
 *
 * The table name is searched in every component of the package.  If more than
 * one component declares a table interface with that name the lookup is
 * ambiguous and is rejected; the caller must then use the fully qualified name.
 */
static PyObject *CFE_MissionLib_Python_Table_GetByAppName(CFE_MissionLib_Python_Interface_t *IntfObj,
                                                          PyObject                          *AppNameObj,
                                                          PyObject                          *TableNameObj)
{
    const EdsLib_DatabaseObject_t *GD;
    EdsLib_IntfDB_InterfaceInfo_t  IntfInfo;
    EdsLib_Id_t                    WrongTypeIntf;
    const char                    *TableName;
    PyObject                      *Matches;
    PyObject                      *Name;
    PyObject                      *Result;
    Py_ssize_t                     NumMatches;
    Py_ssize_t                     i;
    uint8_t                        AppIdx;

    GD = CFE_MissionLib_GetParent(IntfObj->DbObj->IntfDb);

    if (!CFE_MissionLib_Python_Table_FindApp(GD, AppNameObj, &AppIdx))
    {
        return NULL;
    }

    TableName = CFE_MissionLib_Python_Table_GetName(TableNameObj, "Table name", false);
    if (TableName == NULL)
    {
        return NULL;
    }

    Matches = PyList_New(0);
    if (Matches == NULL)
    {
        return NULL;
    }

    Result        = NULL;
    WrongTypeIntf = EDSLIB_ID_INVALID;
    if (CFE_MissionLib_Python_Table_FindInterfaces(IntfObj, AppIdx, TableName, Matches, &WrongTypeIntf) == 0)
    {
        NumMatches = PyList_GET_SIZE(Matches);
        if (NumMatches == 1)
        {
            Result =
                CFE_MissionLib_Python_Table_MakeInfo(IntfObj,
                                                     (EdsLib_Id_t)PyLong_AsUnsignedLong(PyList_GET_ITEM(Matches, 0)),
                                                     false);
        }
        else if (NumMatches > 1)
        {
            /* Replace the ids with names for the message */
            for (i = 0; i < NumMatches; ++i)
            {
                Name = CFE_MissionLib_Python_Table_GetEntityName(
                    GD,
                    (EdsLib_Id_t)PyLong_AsUnsignedLong(PyList_GET_ITEM(Matches, i)));
                if (Name == NULL)
                {
                    break;
                }
                PyList_SetItem(Matches, i, Name); /* steals Name */
            }

            if (i == NumMatches)
            {
                PyErr_Format(PyExc_ValueError,
                             "Table name %R is ambiguous in application %R; use one of the fully qualified names %R",
                             TableNameObj,
                             AppNameObj,
                             Matches);
            }
        }
        else if (EdsLib_Is_Valid(WrongTypeIntf)
                 && EdsLib_IntfDB_GetComponentInterfaceInfo(GD, WrongTypeIntf, &IntfInfo) == EDSLIB_SUCCESS)
        {
            CFE_MissionLib_Python_Table_RaiseWrongType(IntfObj, GD, WrongTypeIntf, IntfInfo.IntfTypeEdsId);
        }
        else
        {
            PyErr_Format(PyExc_LookupError, "Application %R has no table named %R", AppNameObj, TableNameObj);
        }
    }

    Py_DECREF(Matches);
    return Result;
}

/*
 * Look up a single table by its fully qualified name PACKAGE/COMPONENT/INTERFACE
 */
static PyObject *CFE_MissionLib_Python_Table_GetByFullName(CFE_MissionLib_Python_Interface_t *IntfObj,
                                                           PyObject                          *FullNameObj)
{
    const EdsLib_DatabaseObject_t *GD;
    EdsLib_IntfDB_InterfaceInfo_t  IntfInfo;
    EdsLib_Id_t                    CompIntfEdsId;
    const char                    *FullName;

    FullName = CFE_MissionLib_Python_Table_GetName(FullNameObj, "Table name", true);
    if (FullName == NULL)
    {
        return NULL;
    }

    if (!CFE_MissionLib_Python_Table_IsWellFormedFullName(FullName))
    {
        PyErr_Format(PyExc_ValueError,
                     "Table name %R must be fully qualified as 'PACKAGE/COMPONENT/INTERFACE', "
                     "or pass the application and table names separately",
                     FullNameObj);
        return NULL;
    }

    GD = CFE_MissionLib_GetParent(IntfObj->DbObj->IntfDb);

    if (EdsLib_IntfDB_FindComponentInterfaceByFullName(GD, FullName, &CompIntfEdsId) != EDSLIB_SUCCESS
        || EdsLib_IntfDB_GetComponentInterfaceInfo(GD, CompIntfEdsId, &IntfInfo) != EDSLIB_SUCCESS)
    {
        PyErr_Format(PyExc_LookupError, "No component interface named %R", FullNameObj);
        return NULL;
    }

    if (!EdsLib_Is_Match(IntfInfo.IntfTypeEdsId, IntfObj->DeclEdsId))
    {
        CFE_MissionLib_Python_Table_RaiseWrongType(IntfObj, GD, CompIntfEdsId, IntfInfo.IntfTypeEdsId);
        return NULL;
    }

    return CFE_MissionLib_Python_Table_MakeInfo(IntfObj, CompIntfEdsId, false);
}

/*
 * Interface.Table(app_name, table_name) or Interface.Table("APP/COMPONENT/TABLE")
 */
PyObject *CFE_MissionLib_Python_Interface_GetTable(PyObject *obj, PyObject *args)
{
    CFE_MissionLib_Python_Interface_t *IntfObj = (CFE_MissionLib_Python_Interface_t *)obj;
    PyObject                          *arg1    = NULL;
    PyObject                          *arg2    = NULL;

    if (!PyArg_UnpackTuple(args, "Table", 1, 2, &arg1, &arg2))
    {
        return NULL;
    }

    if (!CFE_MissionLib_Python_Table_CheckInterface(IntfObj))
    {
        return NULL;
    }

    if (arg2 == NULL)
    {
        return CFE_MissionLib_Python_Table_GetByFullName(IntfObj, arg1);
    }

    return CFE_MissionLib_Python_Table_GetByAppName(IntfObj, arg1, arg2);
}

/*
 * Interface.Tables([app_name]) - list of TableInfo sorted by fully qualified name
 *
 * Component interfaces of this type which do not map the generic data type to a
 * concrete type (for example the provider side, CFE_TBL/TableService/General)
 * are not tables and are not listed.
 */
PyObject *CFE_MissionLib_Python_Interface_GetTables(PyObject *obj, PyObject *args)
{
    CFE_MissionLib_Python_Interface_t *IntfObj    = (CFE_MissionLib_Python_Interface_t *)obj;
    PyObject                          *AppNameObj = Py_None;
    PyObject                          *Matches;
    PyObject                          *Result;
    PyObject                          *Item;
    const EdsLib_DatabaseObject_t     *GD;
    Py_ssize_t                         i;
    uint16_t                           AppIdx;
    uint16_t                           EndApp;
    uint8_t                            OneAppIdx;

    if (!PyArg_UnpackTuple(args, "Tables", 0, 1, &AppNameObj))
    {
        return NULL;
    }

    if (!CFE_MissionLib_Python_Table_CheckInterface(IntfObj))
    {
        return NULL;
    }

    GD     = CFE_MissionLib_GetParent(IntfObj->DbObj->IntfDb);
    AppIdx = 0;
    EndApp = EdsLib_GetNumPackages(GD);

    /* An EdsId can only address this many packages; beyond it the app index would alias */
    if (EndApp > (EDSLIB_ID_MASK_APP + 1))
    {
        EndApp = EDSLIB_ID_MASK_APP + 1;
    }

    if (AppNameObj != Py_None)
    {
        if (!CFE_MissionLib_Python_Table_FindApp(GD, AppNameObj, &OneAppIdx))
        {
            return NULL;
        }

        AppIdx = OneAppIdx;
        EndApp = AppIdx + 1;
    }

    Matches = PyList_New(0);
    if (Matches == NULL)
    {
        return NULL;
    }

    for (; AppIdx < EndApp; ++AppIdx)
    {
        if (CFE_MissionLib_Python_Table_FindInterfaces(IntfObj, (uint8_t)AppIdx, NULL, Matches, NULL) < 0)
        {
            Py_DECREF(Matches);
            return NULL;
        }
    }

    Result = PyList_New(0);
    for (i = 0; Result != NULL && i < PyList_GET_SIZE(Matches); ++i)
    {
        Item = CFE_MissionLib_Python_Table_MakeInfo(IntfObj,
                                                    (EdsLib_Id_t)PyLong_AsUnsignedLong(PyList_GET_ITEM(Matches, i)),
                                                    true);
        if (Item == NULL || (Item != Py_None && PyList_Append(Result, Item) < 0))
        {
            Py_CLEAR(Result);
        }
        Py_XDECREF(Item);
    }

    Py_DECREF(Matches);

    /* Deterministic order independent of database index assignment */
    if (Result != NULL && PyList_Sort(Result) < 0)
    {
        Py_CLEAR(Result);
    }

    return Result;
}
