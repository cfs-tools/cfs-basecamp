"""
    Copyright 2022 bitValence, Inc.
    All Rights Reserved.

    This program is free software; you can modify and/or redistribute it
    under the terms of the GNU Affero General Public License
    as published by the Free Software Foundation; version 3 with
    attribution addendums as found in the LICENSE.txt.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Affero General Public License for more details.

    Purpose:
      Manage reading/writing cFE files
      
    Notes:
      1. There's no need to differentiate between table files and other
         cFE binary files because the EDS is used to process all binary
         files.
      2. Includes an API for using EDS definitions to read/write file
         data. Files are not part of the EDS <RequiredInterfaceSet> spec
         which is used for command & telemetry messages. The file EDS
         container type definitions can't be directly accessed EdsLib.
         They must be accessed from the RequiredInterface and this interface
         is defined from a Software Bus perspective. The workaround is 
         to define binary files in a proxy telemetry packet.
      3. Proxy telemetry messages are used because command function codes
         complicate things. However telemetry messages create the problem
         that existing CfeTarget classes don't have methods for loading
         telemetry values. Therefore some functionality has been added to
         the CfeFile that may be suitable for higher level classes.
      4. By convention EDS table file interface names must end with "TBL_FILE" 
      5. cFS 7.0.1 default CCSDS header length is 16 bytes and previous
         cFS versions had 12 byte headers. The read() and write() functions
         treat these bytes 4 bytes as unused.
      6. When CFE_MissionLib supports native table queries (nasa/cFS#950),
         tables declared as EDS CFE_TBL/Table required interfaces are read
         and written directly: the cFE file header, table header and table
         data are each encoded with their own EDS definitions. No proxy
         telemetry topic or CCSDS header is involved. Notes 2-5 only apply
         to tables defined with the proxy telemetry convention.
"""

import sys
sys.path.append('..')
import os
import math
import time
import socket
import configparser
import io
import tempfile

import EdsLib

from tools.bcpaths import BcPathMgr

from cfsinterface.edsmission    import EdsMission
from cfsinterface.edsmission    import CfeEdsTarget
from cfsinterface.cfeconstants  import Cfe
    

###############################################################################
"""
The cFS defines the binary header file in cfe_fs.xml:

    typedef struct
    {
        uint32  ContentType;
        uint32  SubType;
        uint32  Length;
        uint32  SpacecraftID;
        uint32  ProcessorID;
        uint32  ApplicationID;

        uint32  TimeSeconds;
        uint32  TimeSubSeconds;

        char    Description[CFE_FS_HDR_DESC_MAX_LEN];  // 32
    } CFE_FS_Header_t;
    64 bytes

The cFS defines the binary header file in cfe_tbl.xml:
    typedef struct
    {
        uint32                   Reserved;
        uint32                   Offset;
        uint32                   NumBytes;
        char                     TableName[CFE_MISSION_TBL_MAX_FULL_NAME_LEN];  // 40 bytes
    } CFE_TBL_File_Hdr_t;
    52 bytes

"""
            
###############################################################################

class CfeFile(CfeEdsTarget):
    """
    This class can be used for all binary files because the files are defined in 
    EDS and a "proxy telemetry" topic ID is used to identify the EDS messages
    that defined the file's contents. See the file prologue notes for more details.
    
    Assumes cFE files are of a reasonable size and the entire file can be read
    into memory.    
    """
    
    CFS_CCSDS_TLM_HDR_LEN = 16  #TODO: This should be configured with the cFS build system
    PROXY_DATA_ROW_START  = 21  # First editable row of a proxy telemetry table (after CCSDS, file & table headers)

    # EDS definitions of the headers that precede the data in every cFE table file
    FS_HDR_EDS_NAME   = 'CFE_FS/Header'
    TBL_HDR_EDS_NAME  = 'CFE_TBL/File_Hdr'
    FS_CONTENT_ID     = 0x63464531  # 'cFE1', CFE_FS_FILE_CONTENT_ID
    FS_SUBTYPE_TBL    = 'TBL_IMG'   # CFE_FS/SubType label for table images

    # Table selection key that identifies the table from the file's table header
    TABLE_AUTO_KEY    = '-- Identify table from file --'

    def __init__(self, mission, target):
        super().__init__(mission, target, EdsMission.TABLE_IF)

        self.path_filename = None
        self.data_loaded = False
        self.tbl_data_array = []   # 2 column matrix with each row containing EDS parameter string and its value
        self.topic_name = None
        self.data_row_start = CfeFile.PROXY_DATA_ROW_START
        self.native = False        # True when the loaded file uses a native EDS table definition
        self.table_dict = self.eds_mission.get_table_dict()  # Native EDS tables: {name: TableInfo}
        self.topic_dict = self.create_table_selection_dict()
        ##print(f'self.topic_dict: {self.topic_dict}')

    def create_table_selection_dict(self):
        """
        Table selection choices: native EDS tables (and an entry to identify the table from
        the file header) followed by any legacy proxy telemetry topics
        """
        proxy_dict = self.eds_mission.get_topic_dict()
        selection = {EdsMission.TOPIC_TBL_TITLE_KEY: proxy_dict.pop(EdsMission.TOPIC_TBL_TITLE_KEY, EdsMission.NULL_ID)}
        if self.eds_mission.has_native_tables():
            selection[CfeFile.TABLE_AUTO_KEY] = None
            selection.update(self.table_dict)
        selection.update(proxy_dict)
        return selection

    def is_native_selection(self, table_name):
        return table_name == CfeFile.TABLE_AUTO_KEY or table_name in self.table_dict

    def extract_data(self, base_object, base_name):
        """
        Inputs:
            base_object: The EDS object to iterate over
            base_name:   The base name for the sub-entities printed to the screen

        Recursive function that iterates over an EDS object and prints the contents of
        the sub-entries to the screen
        """
        
        # Array display string
        if (self.eds_mission.lib_db.IsArray(base_object)):
            ##print("@DEBUG@extract_data()-array: base_object = " + str(base_object))
            ##print("@DEBUG@extract_data()-array: base_name = " + str(base_name))
            for i in range(len(base_object)):
                self.extract_data(base_object[i], f"{base_name}[{i}]")
        # Container display string
        elif (self.eds_mission.lib_db.IsContainer(base_object)):
            ##print("@DEBUG@extract_data()-container: base_object = " + str(base_object))
            ##print("@DEBUG@extract_data()-container: base_name = " + str(base_name))
            for item in base_object:
                self.extract_data(item[1], f"{base_name}.{item[0]}")
        # Everything else (number, enumeration, string, etc.)
        else:
            ##print('{:<60} = {}'.format(base_name, base_object))
            self.tbl_data_array.append([base_name,base_object])


    def read(self, path_filename, topic_name):
        """
        Read a table file. topic_name selects the table definition: a native EDS
        table name, CfeFile.TABLE_AUTO_KEY, or a legacy proxy telemetry topic.
        Returns (error string or None, table data array)
        """
        if self.is_native_selection(topic_name):
            return self.read_native(path_filename, topic_name)

        self.native = False
        self.data_row_start = CfeFile.PROXY_DATA_ROW_START
        self.path_filename = path_filename
        self.topic_name = topic_name 
        self.topic_id = None
        self.data_loaded = False
        self.file_data = None
        self.tbl_data_array = []
        self.err_str = None
        
        ##print('>>>Enter read()')
        if path_filename not in (None,''):
            if os.path.isfile(path_filename):
                try:              
                    with open(self.path_filename, 'rb') as file:
                        self.file_data = file.read()
                    self.file_len       = len(self.file_data)
                    self.file_data_list = list(self.file_data)  # Create list that can be written to (bytes array is immutable)
                    ##print(f'self.file_len: {self.file_len}')
                    
                    """
                    Create a proxy telemetry packet
                      1. Create a CCSDS header with topic ID and length (add 5 to file table length)
                      2. Add CCSDS header len (12 bytes) to file header data length
                      3. Concatentate CCSDS header and table file data
                    """
                    ##print(f'len: {self.file_data[8]}, {self.file_data[9]}, {self.file_data[10]}, {self.file_data[11]}')
                    file_hdr_len_lo = self.file_data[10] << 8 | self.file_data[11]
                    file_hdr_len_hi = self.file_data[8]  << 8 | self.file_data[9]
                    file_hdr_len    = file_hdr_len_hi << 16 | file_hdr_len_lo
                    ##print(f'file_hdr_len: {file_hdr_len}')
                    self.topic_id = self.topic_dict[topic_name] - Cfe.EDS_TLM_TOPIC_ID_OFFSET
                    app_id = list(self.topic_id.to_bytes(2,byteorder='big'))
                    ##print(f'bytes(app_id): {app_id}')
                    app_id_lo = app_id[1]
                    app_id_hi = app_id[0] | 0x08  # Set secondary header bit
                    ##print(f'app_id_hi: {app_id_hi}, app_id_lo: {app_id_lo}')
                    tlm_msg_len = self.file_len + (CfeFile.CFS_CCSDS_TLM_HDR_LEN-7)  # CCSDS msg length is actual message size minus 7
                    ##print(f'self.topic_id: {self.topic_id}, tlm_msg_len: {tlm_msg_len}') 
                    tlm_msg_len = list(tlm_msg_len.to_bytes(2,byteorder='big'))
                    ##print(f'bytes(tlm_msg_len): {tlm_msg_len}')
                    tlm_msg_len_lo = tlm_msg_len[1]
                    tlm_msg_len_hi = tlm_msg_len[0]
                    ##print(f'tlm_len_hi: {tlm_msg_len_hi}, tlm_len_lo: {tlm_msg_len_lo}')
                    # See file prologue notes for four zeroes at the end of the header
                    #                 App ID                Sequence    Length                          Seconds                 SubSecs
                    self.ccsds_hdr = [app_id_hi, app_id_lo, 0xD7, 0xC2, tlm_msg_len_hi, tlm_msg_len_lo, 0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x00, 0x00, 0x00, 0x00]
                    if len(self.ccsds_hdr) != CfeFile.CFS_CCSDS_TLM_HDR_LEN:
                        raise TypeError(f'The proxy telemetry message header length {len(self.ccsds_hdr)} does not equal the expected length {CfeFile.CFS_CCSDS_TLM_HDR_LEN}.') 

                    # Set length in the cFE file header that includes the CCSDS header
                    self.file_len = self.file_len + len(self.ccsds_hdr)
                    self.file_len = list(self.file_len.to_bytes(4,byteorder='big'))
                    ##print(f'bytes(self.file_len): {self.file_len}')
                    self.file_data_list[8]  = self.file_len[0]
                    self.file_data_list[9]  = self.file_len[1]
                    self.file_data_list[10] = self.file_len[2]
                    self.file_data_list[11] = self.file_len[3]

                    # Set app ID in cFE file header
                    app_id = self.topic_id 
                    app_id = list(app_id.to_bytes(2,byteorder='big'))
                    self.file_data_list[20] = app_id[0]
                    self.file_data_list[21] = app_id[1]
                    
                    self.proxy_tlm_msg = bytes(self.ccsds_hdr) + bytes(self.file_data_list)
                    
                    ##print(f'self.proxy_tlm_msg: {self.proxy_tlm_msg}')
                    with open('../../flt-file-server/debug.tbl', 'wb') as binary_file:
                         binary_file.write(self.proxy_tlm_msg)
 
                    # Reversed engineered eds_mission.decode_message() errors
                    # -6 "error unpacking bytes object" topic found but data doesn't match structure definitions
                    # -7 "unable to get argument type"  topic not found 
                    eds_entry, eds_obj = self.eds_mission.decode_message(self.proxy_tlm_msg)
                    ##print('hello')
                    self.extract_data(eds_obj, eds_entry.Name) # extract_data() loads self.tbl_data_array
                    self.data_loaded = True
                    ##print('<<<Exit read()')
                except Exception as e:
                    # Exception: 
                    ##print(f'Exception: {e}')                    
                    self.err_str = f'Read file exception: {str(e)}'
                    
        else:
            # TODO: Remove testing backdoor
            self.tbl_data_array = self.reverse_eng()
            
        return (self.err_str, self.tbl_data_array)


    def write(self):
        """
        """
        return self.write_file(self.path_filename)
        

    def write_file(self, path_filename):
        """
        """
        if self.native:
            return self.write_native(path_filename)

        ##print(f'\n>>>>write_file({path_filename})')
        self.err_str = None
        try:
            byte_data = self.create_byte_data()
            byte_data_list = list(byte_data)
            # Set file header length back to header length
            # TODO: Use EDS to get file header length & resolve what the value should be. 
            byte_data_list[24] = 0
            byte_data_list[25] = 0
            byte_data_list[26] = 0
            byte_data_list[27] = 64
            byte_data = bytes(byte_data_list[16:])  # See file prologue notes for 16 byte header
            with open(path_filename, 'wb') as binary_file:
                binary_file.write(byte_data)
        except Exception as e:    
            self.err_str = str(e)
        return self.err_str


    def update_data_array(self, row, col, value):
        """
        Update a table value. For native EDS tables the value is validated against
        the field's EDS type and ValueError is raised if it cannot be stored exactly.
        """
        if self.native:
            self.update_native_value(row, value)
            return self.tbl_data_array
        self.tbl_data_array[row][col] = value
        return self.tbl_data_array

    ###########################################################################
    # Native EDS table files (CFE_TBL/Table required interfaces)
    ###########################################################################

    def read_native(self, path_filename, table_name):
        """
        Read a cFE table file whose data is defined by an EDS CFE_TBL/Table interface.

        File layout: CFE_FS/Header | CFE_TBL/File_Hdr | table data, each packed with
        its EDS definition. Headers are displayed read-only, data rows are editable.
        """
        self.path_filename = path_filename
        self.topic_name = table_name
        self.native = False
        self.data_loaded = False
        self.tbl_data_array = []
        self.err_str = None
        try:
            if path_filename in (None, ''):
                raise ValueError('No table file selected')
            with open(path_filename, 'rb') as file:
                raw = file.read()
            fs_hdr, tbl_hdr, info, tbl_obj = self.decode_native(raw, table_name)
        except (OSError, ValueError, LookupError, TypeError, RuntimeError) as e:
            self.err_str = f'Read file error: {e}'
            return (self.err_str, self.tbl_data_array)

        self.fs_hdr, self.tbl_hdr, self.table_info, self.tbl_obj = fs_hdr, tbl_hdr, info, tbl_obj
        self.tbl_data_paths = []
        rows = []
        self.flatten(fs_hdr, 'FileHeader', (), rows, None)
        self.flatten(tbl_hdr, 'TableHeader', (), rows, None)
        self.data_row_start = len(rows)
        self.tbl_data_paths = [None] * len(rows)
        self.flatten(tbl_obj, f'{info.AppName}.{info.TableName}', (), rows, self.tbl_data_paths)
        self.tbl_data_array = rows
        self.native = True
        self.data_loaded = True
        return (self.err_str, self.tbl_data_array)

    def decode_native(self, raw, table_name):
        """
        Decode and validate a table file image. Returns (fs_hdr, tbl_hdr, TableInfo, table object).
        Raises ValueError for malformed or mismatched files.
        """
        eds = self.eds_mission
        fs_len = eds.get_packed_size(CfeFile.FS_HDR_EDS_NAME)
        tbl_len = eds.get_packed_size(CfeFile.TBL_HDR_EDS_NAME)
        if len(raw) < fs_len + tbl_len:
            raise ValueError(f'File is {len(raw)} bytes, too short for the {fs_len + tbl_len} byte cFE file and table headers')

        try:
            fs_hdr = eds.get_database_named_entry(CfeFile.FS_HDR_EDS_NAME)(EdsLib.PackedObject(raw[:fs_len]))
        except RuntimeError as e:
            raise ValueError(f'Invalid cFE file header ({e})')
        if int(fs_hdr['ContentType']) != CfeFile.FS_CONTENT_ID:
            raise ValueError(f"Not a cFE file: content type 0x{int(fs_hdr['ContentType']):08X}")
        if str(fs_hdr['SubType']) != CfeFile.FS_SUBTYPE_TBL:
            raise ValueError(f"Not a table file: cFE file subtype {fs_hdr['SubType']}")

        try:
            tbl_hdr = eds.get_database_named_entry(CfeFile.TBL_HDR_EDS_NAME)(EdsLib.PackedObject(raw[fs_len:fs_len + tbl_len]))
        except RuntimeError as e:
            raise ValueError(f'Invalid cFE table header ({e})')

        data = raw[fs_len + tbl_len:]
        offset = int(tbl_hdr['Offset'])
        num_bytes = int(tbl_hdr['NumBytes'])
        if offset != 0:
            raise ValueError(f'Partial table files (offset {offset}) are not supported')
        if len(data) != num_bytes:
            raise ValueError(f'Table header specifies {num_bytes} data bytes but the file contains {len(data)}')

        file_table_name = str(tbl_hdr['TableName'])
        app_name, sep, local_name = file_table_name.partition('.')
        if not sep or not app_name or not local_name:
            raise ValueError(f"Table header name '{file_table_name}' is not of the form APP.TABLE")
        if table_name == CfeFile.TABLE_AUTO_KEY:
            info = eds.find_table(app_name, local_name)
        else:
            info = self.table_dict[table_name]
            # cFE also accepts a numeric instance suffix on the registered table name
            name_matches = info.TableName in (local_name, local_name.rstrip('0123456789'))
            if info.AppName != app_name or not name_matches:
                raise ValueError(f"File contains table '{file_table_name}', not {info.Name}")

        entry = eds.get_database_entry(info.EdsId)
        try:
            tbl_obj = entry(EdsLib.PackedObject(data))
        except RuntimeError as e:
            raise ValueError(f'Table data does not match {info.Name} ({e})')
        # EdsLib ignores trailing bytes when unpacking, so confirm the definition uses all of them
        if len(bytes(EdsLib.PackedObject(tbl_obj))) != len(data):
            raise ValueError(f'Table data length {len(data)} does not match the EDS definition of {info.Name}')

        return fs_hdr, tbl_hdr, info, tbl_obj

    def flatten(self, obj, name, path, rows, paths):
        """
        Append [name, value] rows for every leaf of an EDS object. When paths is a
        list, the access path to each leaf is appended so it can be edited later.
        """
        lib_db = self.eds_mission.lib_db
        if lib_db.IsArray(obj):
            for i in range(len(obj)):
                self.flatten(obj[i], f'{name}[{i}]', path + (i,), rows, paths)
        elif lib_db.IsContainer(obj):
            for key, value in obj:
                self.flatten(value, f'{name}.{key}', path + (key,), rows, paths)
        else:
            rows.append([name, obj])
            if paths is not None:
                paths.append(path)

    def update_native_value(self, row, text):
        """
        Validate a user entered value against the EDS type of the field in this row
        and store it in the table object. Raises ValueError if it cannot be stored
        without being changed (out of range, too long, undefined enumeration, ...).
        """
        if row < self.data_row_start or row >= len(self.tbl_data_array):
            raise ValueError('The file and table headers are write protected')
        path = self.tbl_data_paths[row]
        parent = self.tbl_obj
        for key in path[:-1]:
            parent = parent[key]
        current = parent[path[-1]]
        value = self.convert_value(current, str(text))
        parent[path[-1]] = value
        self.tbl_data_array[row][1] = parent[path[-1]]

    def convert_value(self, current, text):
        """
        Return a new EDS object of the same type as current, holding text. EdsLib wraps
        or truncates silently, so every conversion is checked by reading the value back.
        """
        eds_type = type(current)
        lib_db = self.eds_mission.lib_db
        if lib_db.IsEnum(eds_type) or lib_db.IsNumber(current):
            text = text.strip()
            if not text:
                raise ValueError('A value is required')

        if lib_db.IsEnum(eds_type):
            labels = {label: int(val) for label, val in eds_type}
            if text in labels:
                return eds_type(text)
            try:
                number = self.parse_int(text)
            except ValueError:
                raise ValueError(f"'{text}' is not one of {', '.join(labels)}")
            if number not in labels.values():
                raise ValueError(f'{number} is not a defined value: {labels}')
            return eds_type(number)

        if lib_db.IsNumber(current):
            # EDS Boolean types are numbers whose value reads back as True or False
            if str(current) in ('True', 'False'):
                choices = {'true': True, '1': True, 'false': False, '0': False}
                if text.lower() not in choices:
                    raise ValueError(f"'{text}' is not true, false, 1 or 0")
                return eds_type(choices[text.lower()])
            if float(eds_type(0.5)) == 0.5:
                try:
                    number = float(text)
                except ValueError:
                    raise ValueError(f"'{text}' is not a number")
                if not math.isfinite(number):
                    raise ValueError('Only finite numbers can be stored')
                value = eds_type(number)
                if not math.isfinite(float(value)):
                    raise ValueError(f'{text} is out of range for this field')
                return value
            number = self.parse_int(text)
            try:
                value = eds_type(number)
            except OverflowError:
                raise ValueError(f'{text} is out of range for this field')
            # Compare through str(): EdsLib's int() of a uint64 >= 2**63 is negative
            if int(str(value)) != number:
                raise ValueError(f'{text} is out of range for this field')
            return value

        # Strings are stored as entered: surrounding spaces are kept and empty is allowed
        if not text.isascii() or not text.isprintable():
            raise ValueError('Text must be printable ASCII')
        value = eds_type(text)
        if str(value) != text:
            raise ValueError(f'Text is too long, at most {len(str(value))} characters fit')
        return value

    @staticmethod
    def parse_int(text):
        """Integer in decimal (leading zeros allowed) or with a 0x/0o/0b prefix"""
        for base in (0, 10):
            try:
                return int(text, base)
            except ValueError:
                pass
        raise ValueError(f"'{text}' is not an integer")

    def encode_native(self):
        """
        Return the file image for the loaded table: headers as read, table data re-encoded
        """
        data = bytes(EdsLib.PackedObject(self.tbl_obj))
        if int(self.tbl_hdr['NumBytes']) != len(data):
            raise ValueError(f"Encoded table is {len(data)} bytes, header specifies {int(self.tbl_hdr['NumBytes'])}")
        # Confirm every value survives encoding before anything is written
        decoded = type(self.tbl_obj)(EdsLib.PackedObject(data))
        if str(decoded) != str(self.tbl_obj):
            raise ValueError(f'{self.table_info.Name} could not be encoded without changing its values; the file was not saved')
        return bytes(EdsLib.PackedObject(self.fs_hdr)) + bytes(EdsLib.PackedObject(self.tbl_hdr)) + data

    def write_native(self, path_filename):
        """
        Write the table file. The file is written to a temporary file in the same
        directory and then renamed, so a failure never leaves a partial table file.
        """
        self.err_str = None
        if path_filename in (None, ''):
            self.err_str = 'No file name provided'
            return self.err_str
        tmp_name = None
        try:
            image = self.encode_native()
            # Verify the image decodes to the same table before replacing anything
            self.decode_native(image, self.table_info.Name)
            # Write through symbolic links, as open() would, instead of replacing the link
            target = os.path.realpath(path_filename)
            directory = os.path.dirname(target)
            if os.path.exists(target):
                if not os.access(target, os.W_OK):
                    raise PermissionError(f'{path_filename} is not writable')
                mode = os.stat(target).st_mode & 0o777
            else:
                umask = os.umask(0)
                os.umask(umask)
                mode = 0o666 & ~umask
            fd, tmp_name = tempfile.mkstemp(prefix='.tblmgr-', suffix='.tbl', dir=directory)
            with os.fdopen(fd, 'wb') as tmp_file:
                tmp_file.write(image)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.chmod(tmp_name, mode)  # mkstemp creates owner-only files
            os.replace(tmp_name, target)
            tmp_name = None
            self.path_filename = path_filename
        except (OSError, ValueError, LookupError, TypeError, RuntimeError) as e:
            self.err_str = str(e)
        finally:
            if tmp_name is not None and os.path.exists(tmp_name):
                os.remove(tmp_name)
        return self.err_str

        
    def reverse_eng(self):
        """
        Basecamp's FILE_MGR System Volume table is used 
        
            typedef struct
            {
               
               uint32  State; 
               char    Name[OS_MAX_PATH_LEN];  Defaults to 64

            } FILESYS_Volume_t;


            typedef struct{
               
               FILESYS_Volume_t Volume[FILE_MGR_FILESYS_TBL_VOL_CNT];  Defaults to 4

            } FILESYS_TblData_t;
            272 bytes

    
        Deduced meaning of error codes for eds_object = eds_entry(EdsLib.PackedObject(raw_message))

            RuntimeError: Error -6 unpacking bytes object   # Raw byte length doesn't match length in header 
            RuntimeError: Error -10 unpacking bytes object  # Pass length check length but values/type mismatch?
                                                            # In this case file header length was being validated
                                                            # against the byte array length
        """

        CFE_ES_HK = [
            0x08, 0x40, 0xD7, 0xC2, 0x00, 0x96, 0x00, 0x10, 0x38, 0x3F, 0x00, 0x1E, 0x00, 0x00, 0xD2, 0x46,  # CCSDS Headers (12 bytes)
            0x06, 0x07, 0x63, 0x00, 0x05, 0x00, 0x00, 0xFF, 0x01, 0x04, 0x00, 0x63, 0x00, 0x00, 0x0C, 0x00,  # 145 byte payload
            0x00, 0x00, 0x0C, 0x00, 0x00, 0x00, 0x00, 0x4E, 0x01, 0x00, 0x00, 0x00, 0x03, 0x00, 0x00, 0x00,  # 0x96 = 150 (157 - 7)
            0x03, 0x00, 0x00, 0x00, 0x05, 0x00, 0x00, 0x00, 0x04, 0x00, 0x00, 0x00, 0x0C, 0x00, 0x00, 0x00,
            0x02, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x00,
            0x02, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0xF0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]

        FILE_MGR_SYS_TBL_TLM = [                                                                             # CCSDS Headers (12 bytes)
            0x08, 0x67, 0xD7, 0xC2, 0x01, 0x8D, 0x00, 0x10, 0x38, 0x3F, 0x00, 0x1E,                          # APID 0x67 (61+39+3)
                                                                                                             # Length 0x0189 (404-7=397)
                                                                                                             # cFE File Header (64 bytes)
            0x63, 0x46, 0x45, 0x31, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x01, 0x94, 0x00, 0x00, 0x00, 0x42,  # cFE1.... ...@...B
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x46, 0x69, 0x6c, 0x65, 0x20, 0x73, 0x79, 0x73, 0x74, 0x65, 0x6d, 0x20, 0x76, 0x6f, 0x6c, 0x75,  # File.sys tem.volu
            0x6d, 0x65, 0x73, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # mes..... ........
                                                                                                             # Table Header (56 bytes)
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02, 0x20, 0x46, 0x49, 0x4c, 0x45,  # ........ ....FILE
            0x5f, 0x4d, 0x47, 0x52, 0x2e, 0x46, 0x69, 0x6c, 0x65, 0x53, 0x79, 0x73, 0x54, 0x62, 0x6c, 0x00,  # _MGR.Fil eSysTbl.
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,                                                  # ........
                                                                                                             # Table Data (272 bytes)            
            0x00, 0x00, 0x00, 0x01, 0x2f, 0x72, 0x61, 0x6d,                                                  # ..../ram
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x2f, 0x62, 0x6f, 0x6f, 0x74, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # /boot... ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x2f, 0x61, 0x6c, 0x74, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ..../alt ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]                                                  # ........

        FILE_MGR_SYS_FILE_HDR = [                                                                            # CCSDS Headers (12 bytes)                                                                                                             
            0x08, 0x67, 0xD7, 0xC2, 0x00, 0x45, 0x00, 0x10, 0x38, 0x3F, 0x00, 0x1E,                          # APID 0x67 (61+39+3)
                                                                                                             # cFE File Header (64 bytes)
            0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x4C, 0x00, 0x00, 0x00, 0x42,  # cFE1.... ...@...B
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x46, 0x69, 0x6c, 0x65, 0x20, 0x73, 0x79, 0x73, 0x74, 0x65, 0x6d, 0x20, 0x76, 0x6f, 0x6c, 0x75,  # File.sys tem.volu
            0x6d, 0x65, 0x73, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]  # mes..... ........
            
        FILE_MGR_SYS_TBL_HDR = [                                                                             # CCSDS Headers (12 bytes)
            0x08, 0x67, 0xD7, 0xC2, 0x00, 0x3D, 0x00, 0x10, 0x38, 0x3F, 0x00, 0x1E,                          # APID 0x67 (61+39+3)
                                                                                                             # Table Header (56 bytes)
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02, 0x20, 0x46, 0x49, 0x4c, 0x45,  # ........ ....FILE
            0x5f, 0x4d, 0x47, 0x52, 0x2e, 0x46, 0x69, 0x6c, 0x65, 0x53, 0x79, 0x73, 0x54, 0x62, 0x6c, 0x00,  # _MGR.Fil eSysTbl.
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]                                                  # ........

        FILE_MGR_SYS_TBL_DATA = [                                                                            # CCSDS Headers (12 bytes)
            0x08, 0x67, 0xD7, 0xC2, 0x01, 0x15, 0x00, 0x10, 0x38, 0x3F, 0x00, 0x1E,                          # APID 0x67 (61+39+3)
                                                                                                             # Table Data (272 bytes)
            0x00, 0x00, 0x00, 0x01, 0x2f, 0x72, 0x61, 0x6d,                                                  # ..../ram
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x2f, 0x62, 0x6f, 0x6f, 0x74, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # /boot... ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x2f, 0x61, 0x6c, 0x74, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ..../alt ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  # ........ ........
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]                                                  # ........

        

        #self.save_file('file_mgr_sys_proxy.tbl', bytes(FILE_MGR_SYS_TBL_TLM))
        
        #eds_entry, eds_obj = self.eds_mission.decode_message(bytes(CFE_ES_HK))
        eds_entry, eds_obj = self.eds_mission.decode_message(bytes(FILE_MGR_SYS_TBL_TLM))
        
        print("@REVERSE: eds_entry type %s, value: %s" % (str(type(eds_entry)), str(eds_entry)))
        print("@REVERSE: eds_obj type %s, value: %s" % (str(type(eds_obj)), str(eds_obj)))
        
        self.tbl_data_array = []
        self.extract_data(eds_obj, eds_entry.Name)

        eds_entry = self.eds_mission.get_database_named_entry('FILE_MGR/FileSysTblFile')
        print("@REVERSE: eds_entry type: %s\n@@dir: %s\n@@value: %s" % (str(type(eds_entry)), str(dir(eds_entry)), str(eds_entry)))
        eds_obj = eds_entry()
        print("@REVERSE: eds_obj type: %s\n@@dir: %s\n@@value: %s" % (str(type(eds_obj)), str(dir(eds_obj)), str(eds_obj)))
        pri_hdr = eds_obj.CCSDS
        print("@REVERSE: pri_hdr type: %s\n@@dir: %s\n@@value: %s" % (str(type(pri_hdr)), str(dir(pri_hdr)), str(pri_hdr)))        
        sec_hdr = eds_obj.Sec
        print("@REVERSE: sec_hdr type: %s\n@@dir: %s\n@@value: %s" % (str(type(sec_hdr)), str(dir(sec_hdr)), str(sec_hdr)))        
        payload = eds_obj.Payload
        print("@REVERSE: payload type: %s\n@@dir: %s\n@@value: %s" % (str(type(payload)), str(dir(payload)), str(payload)))   
        
        return self.tbl_data_array


    def load_payload_entry_value(self, payload_name, payload_eds_entry, payload_type, payload_list):
        """
        """
        ##print(f'payload_name={payload_name}, payload_eds_entry={payload_eds_entry}, payload_type={payload_type}, payload_list={payload_list}')
        #todo: Add type check error reporting
        
        value = self.tbl_data_dict[payload_name]
        return value

        
    def create_byte_data(self):
        """
        Create a binary byte data array from data self.tbl_data_array
        """
        ##print(f'\n*** create_byte_data()\ntopic_name: {self.topic_name}\ntopic_id: {self.topic_id}')
        ##print(f'\n***self.tbl_data_array: {self.tbl_data_array}\n')
        ##for entry in self.tbl_data_array:
        ##    print(f'{entry}')
        self.tbl_data_dict = {entry[0][entry[0].find('.')+1:] : entry[1] for entry in self.tbl_data_array} 
        ##print(f'\n***tbl_data_dict: {self.tbl_data_dict}')
               
        eds_id = self.eds_mission.get_eds_id_from_topic(self.topic_name) # 'FILE_MGR/Application/FILE_SYS_TBL_FILE'
        ##print(f'eds_id: {eds_id}')
        self.tlm_entry = self.eds_mission.get_database_entry(eds_id)
        self.tlm_obj   = self.tlm_entry()
        ##print(f'\nself.tlm_entry: {self.tlm_entry}\nself.tlm_obj: {self.tlm_obj}')
        
        """
        The EDS is API is undocumented and I couldn't reverse engineer a clean way to get the payload
        string required for the get_database_named_entry() call. The string is of the form:
            'SAMPLE_APP/TblFile_Payload' or 'FILE_MGR/FileSysTblFile_Payload'
        
        The type of the topic name contains the string. For example 
            EdsLib.DatabaseEntry('basecamp'", "'SAMPLE_APP/TblFile_Payload')        
        
        
        """
        topic_payload = self.eds_mission.get_topic_payload(self.topic_name) # 'FILE_MGR/Application/FILE_SYS_TBL_FILE'
        payload_blob  = str(type(topic_payload)).split(',')[1]
        payload_token = payload_blob[payload_blob.find("'")+1:payload_blob.rfind("'")]
        ##print(f'payload_token: {payload_token}')
        ##print(f'topic_payload({type(topic_payload)}): {topic_payload}\n{dir(topic_payload)}')
        ##print(f'topic_payload_type: {topic_payload_type}')
        ##print(f'items(topic_payload): {topic_payload.items()}')
        ##print(f'keys(topic_payload): {topic_payload.keys()}')
        ##print(f'values(topic_payload): {topic_payload.values()}')
        payload_entry = self.eds_mission.get_database_named_entry(payload_token) # 'FILE_MGR/FileSysTblFile_Payload'
        payload = payload_entry()
        self.payload_struct = self.get_payload_struct(payload_entry, payload, 'Payload')
        
        ##print(f'\n***payload_entry:\n{payload_entry}\npayload:\n{payload}')
        ##print(f'\n***payload_struct:\n{self.payload_struct}')

        eds_payload = self.set_payload_values(self.payload_struct)
        payload = payload_entry(eds_payload)                           
        self.tlm_obj['Payload'] = payload
                            
        packed_tlm = self.eds_mission.get_packed_obj(self.tlm_obj)
        packed_tlm_bytes = bytes(packed_tlm)
        ##print(f'\n***packed_tlm_bytes:\n{packed_tlm_bytes}')
        
        return packed_tlm_bytes
        

###############################################################################

if __name__ == '__main__':
    """
    """

    bc_path_mgr = BcPathMgr()
    
    config = configparser.ConfigParser()
    config.read(bc_path_mgr.get_basecamp_ini_file())

    MISSION = config.get('CFS_TARGET', 'MISSION_NAME')
    CPU     = config.get('CFS_TARGET', 'CPU_NAME')
    
    cfe_file = CfeFile(MISSION, CPU)
    #cfe_file.reverse_eng()
    
    #cfe_cmd_file.process_file('bogus_file', 'FILE_MGR/FileSys_Tbl') # CFE_ES/QueryOneCmd'
    #cfe_cmd_file.process_file('bogus_file', 'CFE_ES/QueryOneCmd', {'Application': 'APP_C_DEMO'})