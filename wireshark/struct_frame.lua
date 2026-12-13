-- Wireshark Dissector for Struct Frame Protocol
-- This dissector supports all standard frame format profiles
--
-- Installation:
--   1. Copy this file to your Wireshark plugins directory:
--      - Windows: %APPDATA%\Wireshark\plugins\
--      - Linux: ~/.local/lib/wireshark/plugins/
--      - macOS: ~/.wireshark/plugins/
--   2. Restart Wireshark
--
-- Usage:
--   The dissector will automatically decode struct-frame protocols
--   based on the start bytes (0x90 for Basic, 0x70-0x78 for Tiny). Message id 0 (package
--   id 0) is a struct-frame system message; its first payload byte names it.

-- Protocol definition
local struct_frame_proto = Proto("struct_frame", "Struct Frame Protocol")

-- Field definitions
local f_start1 = ProtoField.uint8("struct_frame.start1", "Start Byte 1", base.HEX)
local f_start2 = ProtoField.uint8("struct_frame.start2", "Start Byte 2", base.HEX)
local f_header_type = ProtoField.string("struct_frame.header_type", "Header Type")
local f_payload_type = ProtoField.string("struct_frame.payload_type", "Payload Type")
local f_profile_name = ProtoField.string("struct_frame.profile_name", "Profile Name")

-- Payload fields
local f_sequence = ProtoField.uint8("struct_frame.sequence", "Sequence Number", base.DEC)
local f_system_id = ProtoField.uint8("struct_frame.system_id", "System ID", base.DEC)
local f_component_id = ProtoField.uint8("struct_frame.component_id", "Component ID", base.DEC)
local f_length = ProtoField.uint16("struct_frame.length", "Length", base.DEC)
local f_length_lo = ProtoField.uint8("struct_frame.length_lo", "Length Low", base.DEC)
local f_length_hi = ProtoField.uint8("struct_frame.length_hi", "Length High", base.DEC)
local f_package_id = ProtoField.uint8("struct_frame.package_id", "Package ID", base.DEC)
local f_message_id = ProtoField.uint8("struct_frame.message_id", "Message ID", base.DEC)
local f_system_msg_id = ProtoField.uint8("struct_frame.system_msg_id", "System Message ID", base.HEX)
local f_payload = ProtoField.bytes("struct_frame.payload", "Payload Data")
local f_crc1 = ProtoField.uint8("struct_frame.crc1", "CRC Byte 1", base.HEX)
local f_crc2 = ProtoField.uint8("struct_frame.crc2", "CRC Byte 2", base.HEX)
local f_crc_status = ProtoField.string("struct_frame.crc_status", "CRC Status")

struct_frame_proto.fields = {
    f_start1, f_start2, f_header_type, f_payload_type, f_profile_name,
    f_sequence, f_system_id, f_component_id, f_length, f_length_lo, f_length_hi,
    f_package_id, f_message_id, f_system_msg_id, f_payload, f_crc1, f_crc2, f_crc_status
}

-- Payload type mapping (offset from 0x70 base)
local payload_types = {
    [0] = "Minimal",
    [1] = "Default",
    [2] = "ExtendedMsgIds",
    [3] = "ExtendedLength",
    [4] = "Extended",
    [5] = "SysComp",
    [6] = "Seq",
    [7] = "MultiSystemStream",
    [8] = "ExtendedMultiSystemStream"
}

-- Profile name mapping for common combinations
local profile_names = {
    ["BasicDefault"] = "Standard (General Serial/UART)",
    ["TinyMinimal"] = "Sensor (Low-Bandwidth)",
    ["NoneMinimal"] = "IPC (Trusted Inter-Process)",
    ["BasicExtended"] = "Bulk (Large Data Transfers)",
    ["BasicExtendedMultiSystemStream"] = "Network (Multi-Node Mesh)"
}

-- System messages travel as message id 0 (package id 0) of any payload type; the first
-- payload byte is the system message id (sf_system.sf). Their checksum magic comes from that
-- built-in schema, so it needs no preference.
-- tests/test_builtin_sync.py keeps this table in step with the schema.
local system_messages = {
    [0x01] = { "Heartbeat", 58, 250 },
    [0x02] = { "LinkStats", 88, 134 },
    [0x10] = { "Ping", 28, 82 },
    [0x11] = { "Pong", 25, 56 },
    [0x20] = { "LinkTestStart", 70, 72 },
    [0x21] = { "LinkTestAck", 11, 22 },
    [0x22] = { "LinkTestData", 9, 15 },
    [0x23] = { "LinkTestStop", 2, 2 },
    [0x24] = { "LinkTestReport", 107, 39 },
    [0x30] = { "RpcRequest", 31, 99 },
    [0x31] = { "RpcResponse", 24, 68 }
}

-- Payload structure definitions
local payload_structures = {
    [0] = { -- Minimal
        has_sequence = false,
        has_system_id = false,
        has_component_id = false,
        has_length = false,
        length_bytes = 0,
        has_package_id = false,
        has_crc = false
    },
    [1] = { -- Default
        has_sequence = false,
        has_system_id = false,
        has_component_id = false,
        has_length = true,
        length_bytes = 1,
        has_package_id = false,
        has_crc = true
    },
    [2] = { -- ExtendedMsgIds
        has_sequence = false,
        has_system_id = false,
        has_component_id = false,
        has_length = true,
        length_bytes = 1,
        has_package_id = true,
        has_crc = true
    },
    [3] = { -- ExtendedLength
        has_sequence = false,
        has_system_id = false,
        has_component_id = false,
        has_length = true,
        length_bytes = 2,
        has_package_id = false,
        has_crc = true
    },
    [4] = { -- Extended
        has_sequence = false,
        has_system_id = false,
        has_component_id = false,
        has_length = true,
        length_bytes = 2,
        has_package_id = true,
        has_crc = true
    },
    [5] = { -- SysComp
        has_sequence = false,
        has_system_id = true,
        has_component_id = true,
        has_length = true,
        length_bytes = 1,
        has_package_id = false,
        has_crc = true
    },
    [6] = { -- Seq
        has_sequence = true,
        has_system_id = false,
        has_component_id = false,
        has_length = true,
        length_bytes = 1,
        has_package_id = false,
        has_crc = true
    },
    [7] = { -- MultiSystemStream
        has_sequence = true,
        has_system_id = true,
        has_component_id = true,
        has_length = true,
        length_bytes = 1,
        has_package_id = false,
        has_crc = true
    },
    [8] = { -- ExtendedMultiSystemStream
        has_sequence = true,
        has_system_id = true,
        has_component_id = true,
        has_length = true,
        length_bytes = 2,
        has_package_id = true,
        has_crc = true
    }
}

-- Per-message checksum magic bytes.
--
-- struct-frame appends two schema-derived "magic" bytes (MAGIC1, MAGIC2) to the
-- Fletcher-16 input of every framed message, so the checksum can only be checked
-- when the magic bytes of that message are known. They come from the schema, not
-- from the wire. Fill the "Magic bytes" preference with the output of
-- `python wireshark/magic_table.py your_schema.sf` (entries look like
-- `pkg:msg=magic1,magic2;...`, with pkg 0 for packages without a package id).
struct_frame_proto.prefs.magic_table = Pref.string(
    "Magic bytes", "",
    "Per-message checksum magic bytes, e.g. 0:1=27,55;1:2=17,19 (see wireshark/magic_table.py)")

local function lookup_magic(pkg_id, msg_id)
    local table_text = struct_frame_proto.prefs.magic_table or ""
    for pkg, msg, m1, m2 in string.gmatch(table_text, "(%d+):(%d+)=(%d+),(%d+)") do
        if tonumber(pkg) == pkg_id and tonumber(msg) == msg_id then
            return tonumber(m1), tonumber(m2)
        end
    end
    return nil, nil
end

-- Fletcher-16 checksum calculation over a TvbRange. When magic1/magic2 are
-- given they are appended to the data, exactly as every struct-frame runtime does.
function fletcher16(range, magic1, magic2)
    -- Copy into a ByteArray once. Do not probe for methods (e.g. `range.get_index`):
    -- wslua objects raise "No such ... function/property" on unknown members.
    local data = range:bytes()
    local sum1 = 0
    local sum2 = 0

    for i = 0, data:len() - 1 do
        sum1 = (sum1 + data:get_index(i)) % 256
        sum2 = (sum2 + sum1) % 256
    end

    if magic1 ~= nil and magic2 ~= nil then
        sum1 = (sum1 + magic1) % 256
        sum2 = (sum2 + sum1) % 256
        sum1 = (sum1 + magic2) % 256
        sum2 = (sum2 + sum1) % 256
    end
    
    return sum1, sum2
end

-- Main dissector function
function struct_frame_proto.dissector(buffer, pinfo, tree)
    local length = buffer:len()
    if length == 0 then return end
    
    pinfo.cols.protocol = "STRUCT_FRAME"
    
    local offset = 0
    
    -- Detect frame type by examining start bytes
    local first_byte = buffer(0, 1):uint()
    local header_type = nil
    local payload_type_offset = nil
    local start_bytes = 0
    
    if first_byte == 0x90 then
        -- Basic frame (2 start bytes)
        if length < 2 then return end
        header_type = "Basic"
        start_bytes = 2
        payload_type_offset = buffer(1, 1):uint() - 0x70
    elseif first_byte >= 0x70 and first_byte <= 0x78 then
        -- Tiny frame (1 start byte)
        header_type = "Tiny"
        start_bytes = 1
        payload_type_offset = first_byte - 0x70
    else
        -- Could be None frame (no start bytes) or unknown
        -- TODO: None frames cannot be auto-detected since they have no start bytes.
        -- They would require manual configuration or external context.
        return
    end
    
    -- Validate payload type
    if payload_type_offset < 0 or payload_type_offset > 8 then
        return
    end
    
    local payload_type_name = payload_types[payload_type_offset]
    if not payload_type_name then
        return
    end
    
    local structure = payload_structures[payload_type_offset]
    if not structure then
        return
    end
    
    -- Create protocol tree
    local subtree = tree:add(struct_frame_proto, buffer(), "Struct Frame Protocol")
    
    -- Determine profile name
    local profile_name = header_type .. payload_type_name
    local display_name = profile_names[profile_name] or profile_name
    
    -- Add header information
    if header_type == "Basic" then
        subtree:add(f_start1, buffer(0, 1))
        subtree:add(f_start2, buffer(1, 1))
        offset = 2
    elseif header_type == "Tiny" then
        subtree:add(f_start1, buffer(0, 1)):append_text(" (Tiny frame)")
        offset = 1
    end
    
    subtree:add(f_header_type, header_type)
    subtree:add(f_payload_type, payload_type_name)
    subtree:add(f_profile_name, display_name)
    
    -- Parse payload header fields according to structure
    local payload_length = nil
    local crc_start_offset = nil
    
    -- Sequence number
    if structure.has_sequence then
        if offset + 1 > length then return end
        subtree:add(f_sequence, buffer(offset, 1))
        offset = offset + 1
    end
    
    -- System ID and Component ID
    if structure.has_system_id then
        if offset + 1 > length then return end
        subtree:add(f_system_id, buffer(offset, 1))
        offset = offset + 1
    end
    
    if structure.has_component_id then
        if offset + 1 > length then return end
        subtree:add(f_component_id, buffer(offset, 1))
        offset = offset + 1
    end
    
    -- Length field
    if structure.has_length then
        if structure.length_bytes == 1 then
            if offset + 1 > length then return end
            payload_length = buffer(offset, 1):uint()
            subtree:add(f_length, buffer(offset, 1))
            offset = offset + 1
        elseif structure.length_bytes == 2 then
            if offset + 2 > length then return end
            local len_lo = buffer(offset, 1):uint()
            local len_hi = buffer(offset + 1, 1):uint()
            payload_length = len_lo + (len_hi * 256)
            subtree:add(f_length_lo, buffer(offset, 1))
            subtree:add(f_length_hi, buffer(offset + 1, 1))
            local combined_length = subtree:add(f_length, payload_length)
            combined_length:set_generated()
            offset = offset + 2
        end
    end
    
    -- Package ID
    local pkg_id_value = 0
    if structure.has_package_id then
        if offset + 1 > length then return end
        subtree:add(f_package_id, buffer(offset, 1))
        pkg_id_value = buffer(offset, 1):uint()
        offset = offset + 1
    end
    
    -- Message ID
    if offset + 1 > length then return end
    local msg_id = buffer(offset, 1):uint()
    local msg_item = subtree:add(f_message_id, buffer(offset, 1))
    offset = offset + 1

    -- Message id 0 of package 0 is a system message: the first payload byte names it.
    local is_system = msg_id == 0 and pkg_id_value == 0
    local sys_msg_id = nil
    local system_message = nil
    if is_system then
        if offset + 1 > length then return end
        sys_msg_id = buffer(offset, 1):uint()
        system_message = system_messages[sys_msg_id]
        msg_item:append_text(" (system message)")
        subtree:add(f_system_msg_id, buffer(offset, 1)):append_text(
            system_message and (" (" .. system_message[1] .. ")") or " (unknown system message)")
    end
    
    -- Payload data
    local expected_payload_len = payload_length or (length - offset)
    if structure.has_crc then
        expected_payload_len = expected_payload_len - 2
    end
    
    if payload_length then
        crc_start_offset = start_bytes
        if offset + payload_length > length then
            -- Incomplete frame
            pinfo.cols.info = string.format("%s (incomplete)", display_name)
            return
        end
        
        -- The SYS_MSG_ID byte of a system message is shown as its own field.
        local skip = is_system and 1 or 0
        if payload_length > skip then
            subtree:add(f_payload, buffer(offset + skip, payload_length - skip))
        end
        offset = offset + payload_length
    else
        -- Minimal format - payload extends to end (minus CRC if present)
        local remaining = length - offset
        if structure.has_crc then
            remaining = remaining - 2
        end
        
        local skip = is_system and 1 or 0
        if remaining > skip then
            subtree:add(f_payload, buffer(offset + skip, remaining - skip))
        end
        if remaining > 0 then
            offset = offset + remaining
        end
    end
    
    -- CRC
    if structure.has_crc then
        if offset + 2 > length then return end
        
        subtree:add(f_crc1, buffer(offset, 1))
        subtree:add(f_crc2, buffer(offset + 1, 1))
        
        local received_crc1 = buffer(offset, 1):uint()
        local received_crc2 = buffer(offset + 1, 1):uint()
        
        -- Calculate CRC over the data (excluding start bytes and CRC itself)
        if crc_start_offset then
            local crc_data_len = offset - crc_start_offset
            local crc_data = buffer(crc_start_offset, crc_data_len)
            local magic1, magic2
            if is_system then
                if system_message then magic1, magic2 = system_message[2], system_message[3] end
            else
                magic1, magic2 = lookup_magic(pkg_id_value, msg_id)
            end
            local calc_crc1, calc_crc2 = fletcher16(crc_data, magic1, magic2)
            
            if calc_crc1 == received_crc1 and calc_crc2 == received_crc2 then
                subtree:add(f_crc_status, "Valid"):set_generated()
            elseif magic1 == nil then
                -- The checksum depends on schema-derived magic bytes we were not
                -- given, so a mismatch proves nothing about the frame.
                subtree:add(f_crc_status, is_system and "Unverified (unknown system message)"
                    or string.format("Unverified (no magic bytes configured for package %d, message %d)",
                                     pkg_id_value, msg_id)):set_generated()
            else
                subtree:add(f_crc_status, string.format("Invalid (expected: 0x%02X 0x%02X)", calc_crc1, calc_crc2)):set_generated()
            end
        end
        
        offset = offset + 2
    end
    
    -- Update info column
    if is_system then
        pinfo.cols.info = string.format("%s - System message: %s", display_name,
            system_message and system_message[1] or string.format("unknown 0x%02X", sys_msg_id))
    else
        pinfo.cols.info = string.format("%s - Msg ID: %d", display_name, msg_id)
    end
end

-- Register the dissector
-- Register on a custom DLT for PCAP files
-- User DLT 0 (pcap LINKTYPE 147) is exposed as wtap encap 45 by tshark
-- (for example, run: tshark -T fields -e frame.encap_type on a LINKTYPE_USER0 pcap).
local wtap_encap_table = DissectorTable.get("wtap_encap")
local USER_DLT = 45  -- User DLT 0
wtap_encap_table:add(USER_DLT, struct_frame_proto)

-- Also register as a heuristic dissector for UDP
function heuristic_checker(buffer, pinfo, tree)
    -- Check if this looks like a struct-frame packet
    if buffer:len() < 2 then
        return false
    end
    
    local first_byte = buffer(0, 1):uint()
    
    -- Check for Basic frame (0x90 followed by 0x70-0x78)
    if first_byte == 0x90 then
        if buffer:len() < 2 then return false end
        local second_byte = buffer(1, 1):uint()
        if second_byte >= 0x70 and second_byte <= 0x78 then
            struct_frame_proto.dissector(buffer, pinfo, tree)
            return true
        end
    end
    
    -- Check for Tiny frame (0x70-0x78)
    if first_byte >= 0x70 and first_byte <= 0x78 then
        struct_frame_proto.dissector(buffer, pinfo, tree)
        return true
    end
    
    return false
end

-- Register heuristic dissector for UDP
struct_frame_proto:register_heuristic("udp", heuristic_checker)

-- Also register for TCP
struct_frame_proto:register_heuristic("tcp", heuristic_checker)

-- Optional: Register on specific UDP/TCP ports
-- Uncomment and modify the port number as needed for your application
-- local udp_port = DissectorTable.get("udp.port")
-- udp_port:add(YOUR_PORT_NUMBER, struct_frame_proto)

print("Struct Frame dissector loaded successfully")
