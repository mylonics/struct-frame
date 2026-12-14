// Struct-frame boilerplate: frame parser package

// Byte buffers: Node's Buffer under Node.js, a Uint8Array-based ByteBuffer elsewhere (browsers)
export { Buffer, ByteBuffer, ByteBufferStatics } from './bytes';
export type { ByteBufferConstructor } from './bytes';

// Struct base class for message types
export { MessageBase } from './struct-base';
export type { MessageConstructor } from './struct-base';

// Base utilities and generic parser infrastructure
export type { FrameMsgInfo, FrameParserConfig } from './frame-base';
export {
    FrameMsgStatus,
    createFrameMsgInfo,
    fletcherChecksum,
    fletcherChecksumExt,
    // Generic parser class (use createFrameParserClass for type-safe wrappers)
    GenericFrameParser,
    GenericParserState,
    createFrameParserClass,
    // Shared payload parsing functions
    validatePayloadWithCrc,
    validatePayloadMinimal,
    encodePayloadWithCrc,
    encodePayloadMinimal,
} from './frame-base';

// Frame headers - Start byte patterns and header types
export type { HeaderConfig } from './frame-headers';
export {
    HeaderType,
    BASIC_START_BYTE,
    PAYLOAD_TYPE_BASE,
    UBX_SYNC1,
    UBX_SYNC2,
    MAVLINK_V1_STX,
    MAVLINK_V2_STX,
    MAX_PAYLOAD_TYPE,
    HEADER_NONE_CONFIG,
    HEADER_TINY_CONFIG,
    HEADER_BASIC_CONFIG,
    HEADER_UBX_CONFIG,
    HEADER_MAVLINK_V1_CONFIG,
    HEADER_MAVLINK_V2_CONFIG,
} from './frame-headers';

// Payload types - Message structure definitions
export type { PayloadConfig } from './payload-types';
export {
    PayloadType,
    MAX_PAYLOAD_TYPE_VALUE,
    payloadHeaderSize,
    payloadFooterSize,
    payloadOverhead,
    payloadMaxPayload,
    PAYLOAD_MINIMAL_CONFIG,
    PAYLOAD_DEFAULT_CONFIG,
    PAYLOAD_EXTENDED_MSG_IDS_CONFIG,
    PAYLOAD_EXTENDED_LENGTH_CONFIG,
    PAYLOAD_EXTENDED_CONFIG,
    PAYLOAD_SYS_COMP_CONFIG,
    PAYLOAD_SEQ_CONFIG,
    PAYLOAD_MULTI_SYSTEM_STREAM_CONFIG,
    PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG,
} from './payload-types';

// Frame profiles - Pre-defined Header + Payload combinations
export type { FrameProfileConfig, EncodeOptions, MessageInfo, GetMessageInfo } from './frame-profiles';
export {
    // Profile helper functions
    createProfileConfig,
    profileHeaderSize,
    profileFooterSize,
    profileOverhead,
    // Profile configurations
    ProfileStandardConfig,
    ProfileSensorConfig,
    ProfileIPCConfig,
    ProfileBulkConfig,
    ProfileNetworkConfig,
    // Generic encode/parse functions
    encodeMessage,
    parseFrameWithCrc,
    parseFrameMinimal,
    // BufferReader/BufferWriter/AccumulatingReader base classes
    BufferReader,
    BufferWriter,
    AccumulatingReader,
    AccumulatingReaderState,
} from './frame-profiles';
export type { ParserDiagnostics } from './frame-profiles';

// System messages - struct-frame's own messages (message id 0 of any profile)
export type { SystemMessage, SystemEncodeOptions } from './system-frames';
export {
    SYSTEM_MSG_ID,
    MAX_TAIL as SYSTEM_MAX_TAIL,
    TAIL_MESSAGES as SYSTEM_TAIL_MESSAGES,
    tailLimit as systemTailLimit,
    systemMessageInfo,
    systemMessageClass,
    encodeSystemMessage,
    decodeSystemMessage,
} from './system-frames';
export * as sfSystem from './sf-system.structframe';

// SystemNode - a link endpoint with the heartbeat service (conformance section 9.5)
export type { NodeEvents, NodeDiagnostics, SystemHandler, SystemNodeOptions, WirePackage } from './system-node';
export { SystemNode, Peer, HeartbeatConfig, u32Diff, combineWireHashes } from './system-node';

// Latency probe - round-trip times with Ping/Pong (conformance section 9.6)
export type { ClockUs, LatencyReport, LatencyProbeOptions } from './latency';
export { LatencyProbe, summarize as summarizeLatency, percentile, formatLatencyReport } from './latency';

// Link tests - throughput and integrity sessions (conformance section 9.7)
export type { LinkTestState, LinkTestStartOptions } from './link-test';
export {
    prbs,
    splitmix32,
    LinkTestCounter,
    LinkTestResponder,
    LinkTestRunner,
    LinkTestResult,
    LINK_TEST_WINDOW,
    LINK_TEST_MAX_BURST,
    LINK_TEST_IDLE_GRACE_MS,
} from './link-test';
