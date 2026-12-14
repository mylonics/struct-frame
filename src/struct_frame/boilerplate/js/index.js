"use strict";
// Struct-frame boilerplate: frame parser package
var __createBinding = (this && this.__createBinding) || (Object.create ? (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    var desc = Object.getOwnPropertyDescriptor(m, k);
    if (!desc || ("get" in desc ? !m.__esModule : desc.writable || desc.configurable)) {
      desc = { enumerable: true, get: function() { return m[k]; } };
    }
    Object.defineProperty(o, k2, desc);
}) : (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    o[k2] = m[k];
}));
var __setModuleDefault = (this && this.__setModuleDefault) || (Object.create ? (function(o, v) {
    Object.defineProperty(o, "default", { enumerable: true, value: v });
}) : function(o, v) {
    o["default"] = v;
});
var __importStar = (this && this.__importStar) || (function () {
    var ownKeys = function(o) {
        ownKeys = Object.getOwnPropertyNames || function (o) {
            var ar = [];
            for (var k in o) if (Object.prototype.hasOwnProperty.call(o, k)) ar[ar.length] = k;
            return ar;
        };
        return ownKeys(o);
    };
    return function (mod) {
        if (mod && mod.__esModule) return mod;
        var result = {};
        if (mod != null) for (var k = ownKeys(mod), i = 0; i < k.length; i++) if (k[i] !== "default") __createBinding(result, mod, k[i]);
        __setModuleDefault(result, mod);
        return result;
    };
})();
Object.defineProperty(exports, "__esModule", { value: true });
exports.ProfileSensorConfig = exports.ProfileStandardConfig = exports.profileOverhead = exports.profileFooterSize = exports.profileHeaderSize = exports.createProfileConfig = exports.PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG = exports.PAYLOAD_MULTI_SYSTEM_STREAM_CONFIG = exports.PAYLOAD_SEQ_CONFIG = exports.PAYLOAD_SYS_COMP_CONFIG = exports.PAYLOAD_EXTENDED_CONFIG = exports.PAYLOAD_EXTENDED_LENGTH_CONFIG = exports.PAYLOAD_EXTENDED_MSG_IDS_CONFIG = exports.PAYLOAD_DEFAULT_CONFIG = exports.PAYLOAD_MINIMAL_CONFIG = exports.payloadMaxPayload = exports.payloadOverhead = exports.payloadFooterSize = exports.payloadHeaderSize = exports.MAX_PAYLOAD_TYPE_VALUE = exports.PayloadType = exports.HEADER_MAVLINK_V2_CONFIG = exports.HEADER_MAVLINK_V1_CONFIG = exports.HEADER_UBX_CONFIG = exports.HEADER_BASIC_CONFIG = exports.HEADER_TINY_CONFIG = exports.HEADER_NONE_CONFIG = exports.MAX_PAYLOAD_TYPE = exports.MAVLINK_V2_STX = exports.MAVLINK_V1_STX = exports.UBX_SYNC2 = exports.UBX_SYNC1 = exports.PAYLOAD_TYPE_BASE = exports.BASIC_START_BYTE = exports.HeaderType = exports.encodePayloadMinimal = exports.encodePayloadWithCrc = exports.validatePayloadMinimal = exports.validatePayloadWithCrc = exports.createFrameParserClass = exports.GenericParserState = exports.GenericFrameParser = exports.fletcherChecksumExt = exports.fletcherChecksum = exports.createFrameMsgInfo = exports.FrameMsgStatus = exports.MessageBase = exports.ByteBufferStatics = exports.ByteBuffer = exports.Buffer = void 0;
exports.LINK_TEST_IDLE_GRACE_MS = exports.LINK_TEST_MAX_BURST = exports.LINK_TEST_WINDOW = exports.LinkTestResult = exports.LinkTestRunner = exports.LinkTestResponder = exports.LinkTestCounter = exports.splitmix32 = exports.prbs = exports.formatLatencyReport = exports.percentile = exports.summarizeLatency = exports.LatencyProbe = exports.combineWireHashes = exports.u32Diff = exports.HeartbeatConfig = exports.Peer = exports.SystemNode = exports.sfSystem = exports.decodeSystemMessage = exports.encodeSystemMessage = exports.systemMessageClass = exports.systemMessageInfo = exports.systemTailLimit = exports.SYSTEM_TAIL_MESSAGES = exports.SYSTEM_MAX_TAIL = exports.SYSTEM_MSG_ID = exports.AccumulatingReaderState = exports.AccumulatingReader = exports.BufferWriter = exports.BufferReader = exports.parseFrameMinimal = exports.parseFrameWithCrc = exports.encodeMessage = exports.ProfileNetworkConfig = exports.ProfileBulkConfig = exports.ProfileIPCConfig = void 0;
// Byte buffers: Node's Buffer under Node.js, a Uint8Array-based ByteBuffer elsewhere (browsers)
var bytes_1 = require("./bytes");
Object.defineProperty(exports, "Buffer", { enumerable: true, get: function () { return bytes_1.Buffer; } });
Object.defineProperty(exports, "ByteBuffer", { enumerable: true, get: function () { return bytes_1.ByteBuffer; } });
Object.defineProperty(exports, "ByteBufferStatics", { enumerable: true, get: function () { return bytes_1.ByteBufferStatics; } });
// Struct base class for message types
var struct_base_1 = require("./struct-base");
Object.defineProperty(exports, "MessageBase", { enumerable: true, get: function () { return struct_base_1.MessageBase; } });
var frame_base_1 = require("./frame-base");
Object.defineProperty(exports, "FrameMsgStatus", { enumerable: true, get: function () { return frame_base_1.FrameMsgStatus; } });
Object.defineProperty(exports, "createFrameMsgInfo", { enumerable: true, get: function () { return frame_base_1.createFrameMsgInfo; } });
Object.defineProperty(exports, "fletcherChecksum", { enumerable: true, get: function () { return frame_base_1.fletcherChecksum; } });
Object.defineProperty(exports, "fletcherChecksumExt", { enumerable: true, get: function () { return frame_base_1.fletcherChecksumExt; } });
// Generic parser class (use createFrameParserClass for type-safe wrappers)
Object.defineProperty(exports, "GenericFrameParser", { enumerable: true, get: function () { return frame_base_1.GenericFrameParser; } });
Object.defineProperty(exports, "GenericParserState", { enumerable: true, get: function () { return frame_base_1.GenericParserState; } });
Object.defineProperty(exports, "createFrameParserClass", { enumerable: true, get: function () { return frame_base_1.createFrameParserClass; } });
// Shared payload parsing functions
Object.defineProperty(exports, "validatePayloadWithCrc", { enumerable: true, get: function () { return frame_base_1.validatePayloadWithCrc; } });
Object.defineProperty(exports, "validatePayloadMinimal", { enumerable: true, get: function () { return frame_base_1.validatePayloadMinimal; } });
Object.defineProperty(exports, "encodePayloadWithCrc", { enumerable: true, get: function () { return frame_base_1.encodePayloadWithCrc; } });
Object.defineProperty(exports, "encodePayloadMinimal", { enumerable: true, get: function () { return frame_base_1.encodePayloadMinimal; } });
var frame_headers_1 = require("./frame-headers");
Object.defineProperty(exports, "HeaderType", { enumerable: true, get: function () { return frame_headers_1.HeaderType; } });
Object.defineProperty(exports, "BASIC_START_BYTE", { enumerable: true, get: function () { return frame_headers_1.BASIC_START_BYTE; } });
Object.defineProperty(exports, "PAYLOAD_TYPE_BASE", { enumerable: true, get: function () { return frame_headers_1.PAYLOAD_TYPE_BASE; } });
Object.defineProperty(exports, "UBX_SYNC1", { enumerable: true, get: function () { return frame_headers_1.UBX_SYNC1; } });
Object.defineProperty(exports, "UBX_SYNC2", { enumerable: true, get: function () { return frame_headers_1.UBX_SYNC2; } });
Object.defineProperty(exports, "MAVLINK_V1_STX", { enumerable: true, get: function () { return frame_headers_1.MAVLINK_V1_STX; } });
Object.defineProperty(exports, "MAVLINK_V2_STX", { enumerable: true, get: function () { return frame_headers_1.MAVLINK_V2_STX; } });
Object.defineProperty(exports, "MAX_PAYLOAD_TYPE", { enumerable: true, get: function () { return frame_headers_1.MAX_PAYLOAD_TYPE; } });
Object.defineProperty(exports, "HEADER_NONE_CONFIG", { enumerable: true, get: function () { return frame_headers_1.HEADER_NONE_CONFIG; } });
Object.defineProperty(exports, "HEADER_TINY_CONFIG", { enumerable: true, get: function () { return frame_headers_1.HEADER_TINY_CONFIG; } });
Object.defineProperty(exports, "HEADER_BASIC_CONFIG", { enumerable: true, get: function () { return frame_headers_1.HEADER_BASIC_CONFIG; } });
Object.defineProperty(exports, "HEADER_UBX_CONFIG", { enumerable: true, get: function () { return frame_headers_1.HEADER_UBX_CONFIG; } });
Object.defineProperty(exports, "HEADER_MAVLINK_V1_CONFIG", { enumerable: true, get: function () { return frame_headers_1.HEADER_MAVLINK_V1_CONFIG; } });
Object.defineProperty(exports, "HEADER_MAVLINK_V2_CONFIG", { enumerable: true, get: function () { return frame_headers_1.HEADER_MAVLINK_V2_CONFIG; } });
var payload_types_1 = require("./payload-types");
Object.defineProperty(exports, "PayloadType", { enumerable: true, get: function () { return payload_types_1.PayloadType; } });
Object.defineProperty(exports, "MAX_PAYLOAD_TYPE_VALUE", { enumerable: true, get: function () { return payload_types_1.MAX_PAYLOAD_TYPE_VALUE; } });
Object.defineProperty(exports, "payloadHeaderSize", { enumerable: true, get: function () { return payload_types_1.payloadHeaderSize; } });
Object.defineProperty(exports, "payloadFooterSize", { enumerable: true, get: function () { return payload_types_1.payloadFooterSize; } });
Object.defineProperty(exports, "payloadOverhead", { enumerable: true, get: function () { return payload_types_1.payloadOverhead; } });
Object.defineProperty(exports, "payloadMaxPayload", { enumerable: true, get: function () { return payload_types_1.payloadMaxPayload; } });
Object.defineProperty(exports, "PAYLOAD_MINIMAL_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_MINIMAL_CONFIG; } });
Object.defineProperty(exports, "PAYLOAD_DEFAULT_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_DEFAULT_CONFIG; } });
Object.defineProperty(exports, "PAYLOAD_EXTENDED_MSG_IDS_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_EXTENDED_MSG_IDS_CONFIG; } });
Object.defineProperty(exports, "PAYLOAD_EXTENDED_LENGTH_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_EXTENDED_LENGTH_CONFIG; } });
Object.defineProperty(exports, "PAYLOAD_EXTENDED_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_EXTENDED_CONFIG; } });
Object.defineProperty(exports, "PAYLOAD_SYS_COMP_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_SYS_COMP_CONFIG; } });
Object.defineProperty(exports, "PAYLOAD_SEQ_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_SEQ_CONFIG; } });
Object.defineProperty(exports, "PAYLOAD_MULTI_SYSTEM_STREAM_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_MULTI_SYSTEM_STREAM_CONFIG; } });
Object.defineProperty(exports, "PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG", { enumerable: true, get: function () { return payload_types_1.PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG; } });
var frame_profiles_1 = require("./frame-profiles");
// Profile helper functions
Object.defineProperty(exports, "createProfileConfig", { enumerable: true, get: function () { return frame_profiles_1.createProfileConfig; } });
Object.defineProperty(exports, "profileHeaderSize", { enumerable: true, get: function () { return frame_profiles_1.profileHeaderSize; } });
Object.defineProperty(exports, "profileFooterSize", { enumerable: true, get: function () { return frame_profiles_1.profileFooterSize; } });
Object.defineProperty(exports, "profileOverhead", { enumerable: true, get: function () { return frame_profiles_1.profileOverhead; } });
// Profile configurations
Object.defineProperty(exports, "ProfileStandardConfig", { enumerable: true, get: function () { return frame_profiles_1.ProfileStandardConfig; } });
Object.defineProperty(exports, "ProfileSensorConfig", { enumerable: true, get: function () { return frame_profiles_1.ProfileSensorConfig; } });
Object.defineProperty(exports, "ProfileIPCConfig", { enumerable: true, get: function () { return frame_profiles_1.ProfileIPCConfig; } });
Object.defineProperty(exports, "ProfileBulkConfig", { enumerable: true, get: function () { return frame_profiles_1.ProfileBulkConfig; } });
Object.defineProperty(exports, "ProfileNetworkConfig", { enumerable: true, get: function () { return frame_profiles_1.ProfileNetworkConfig; } });
// Generic encode/parse functions
Object.defineProperty(exports, "encodeMessage", { enumerable: true, get: function () { return frame_profiles_1.encodeMessage; } });
Object.defineProperty(exports, "parseFrameWithCrc", { enumerable: true, get: function () { return frame_profiles_1.parseFrameWithCrc; } });
Object.defineProperty(exports, "parseFrameMinimal", { enumerable: true, get: function () { return frame_profiles_1.parseFrameMinimal; } });
// BufferReader/BufferWriter/AccumulatingReader base classes
Object.defineProperty(exports, "BufferReader", { enumerable: true, get: function () { return frame_profiles_1.BufferReader; } });
Object.defineProperty(exports, "BufferWriter", { enumerable: true, get: function () { return frame_profiles_1.BufferWriter; } });
Object.defineProperty(exports, "AccumulatingReader", { enumerable: true, get: function () { return frame_profiles_1.AccumulatingReader; } });
Object.defineProperty(exports, "AccumulatingReaderState", { enumerable: true, get: function () { return frame_profiles_1.AccumulatingReaderState; } });
var system_frames_1 = require("./system-frames");
Object.defineProperty(exports, "SYSTEM_MSG_ID", { enumerable: true, get: function () { return system_frames_1.SYSTEM_MSG_ID; } });
Object.defineProperty(exports, "SYSTEM_MAX_TAIL", { enumerable: true, get: function () { return system_frames_1.MAX_TAIL; } });
Object.defineProperty(exports, "SYSTEM_TAIL_MESSAGES", { enumerable: true, get: function () { return system_frames_1.TAIL_MESSAGES; } });
Object.defineProperty(exports, "systemTailLimit", { enumerable: true, get: function () { return system_frames_1.tailLimit; } });
Object.defineProperty(exports, "systemMessageInfo", { enumerable: true, get: function () { return system_frames_1.systemMessageInfo; } });
Object.defineProperty(exports, "systemMessageClass", { enumerable: true, get: function () { return system_frames_1.systemMessageClass; } });
Object.defineProperty(exports, "encodeSystemMessage", { enumerable: true, get: function () { return system_frames_1.encodeSystemMessage; } });
Object.defineProperty(exports, "decodeSystemMessage", { enumerable: true, get: function () { return system_frames_1.decodeSystemMessage; } });
exports.sfSystem = __importStar(require("./sf-system.structframe"));
var system_node_1 = require("./system-node");
Object.defineProperty(exports, "SystemNode", { enumerable: true, get: function () { return system_node_1.SystemNode; } });
Object.defineProperty(exports, "Peer", { enumerable: true, get: function () { return system_node_1.Peer; } });
Object.defineProperty(exports, "HeartbeatConfig", { enumerable: true, get: function () { return system_node_1.HeartbeatConfig; } });
Object.defineProperty(exports, "u32Diff", { enumerable: true, get: function () { return system_node_1.u32Diff; } });
Object.defineProperty(exports, "combineWireHashes", { enumerable: true, get: function () { return system_node_1.combineWireHashes; } });
var latency_1 = require("./latency");
Object.defineProperty(exports, "LatencyProbe", { enumerable: true, get: function () { return latency_1.LatencyProbe; } });
Object.defineProperty(exports, "summarizeLatency", { enumerable: true, get: function () { return latency_1.summarize; } });
Object.defineProperty(exports, "percentile", { enumerable: true, get: function () { return latency_1.percentile; } });
Object.defineProperty(exports, "formatLatencyReport", { enumerable: true, get: function () { return latency_1.formatLatencyReport; } });
var link_test_1 = require("./link-test");
Object.defineProperty(exports, "prbs", { enumerable: true, get: function () { return link_test_1.prbs; } });
Object.defineProperty(exports, "splitmix32", { enumerable: true, get: function () { return link_test_1.splitmix32; } });
Object.defineProperty(exports, "LinkTestCounter", { enumerable: true, get: function () { return link_test_1.LinkTestCounter; } });
Object.defineProperty(exports, "LinkTestResponder", { enumerable: true, get: function () { return link_test_1.LinkTestResponder; } });
Object.defineProperty(exports, "LinkTestRunner", { enumerable: true, get: function () { return link_test_1.LinkTestRunner; } });
Object.defineProperty(exports, "LinkTestResult", { enumerable: true, get: function () { return link_test_1.LinkTestResult; } });
Object.defineProperty(exports, "LINK_TEST_WINDOW", { enumerable: true, get: function () { return link_test_1.LINK_TEST_WINDOW; } });
Object.defineProperty(exports, "LINK_TEST_MAX_BURST", { enumerable: true, get: function () { return link_test_1.LINK_TEST_MAX_BURST; } });
Object.defineProperty(exports, "LINK_TEST_IDLE_GRACE_MS", { enumerable: true, get: function () { return link_test_1.LINK_TEST_IDLE_GRACE_MS; } });
