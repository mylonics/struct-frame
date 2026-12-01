// Struct-frame boilerplate: frame parser base utilities
// NOTE: This file is the TypeScript source of the GenericFrameParser and related helpers.
// The JavaScript twin is boilerplate/js/frame-base.js. Any algorithm fix MUST be applied
// to both files.

// Fletcher-16 checksum calculation
export function fletcherChecksum(buffer: Uint8Array | number[], start: number = 0, end?: number, 
                                 init1: number = 0, init2: number = 0): [number, number] {
    if (end === undefined) {
        end = buffer.length;
    }

    let byte1 = 0;
    let byte2 = 0;

    for (let i = start; i < end; i++) {
        byte1 = (byte1 + buffer[i]) & 0xFF;
        byte2 = (byte2 + byte1) & 0xFF;
    }

    // Add magic numbers at the end
    byte1 = (byte1 + init1) & 0xFF;
    byte2 = (byte2 + byte1) & 0xFF;
    byte1 = (byte1 + init2) & 0xFF;
    byte2 = (byte2 + byte1) & 0xFF;

    return [byte1, byte2];
}

// Extension-aware Fletcher-16 checksum.
// Computes: Fletcher(buffer[start:baseEnd]) -> mix magic1/magic2 -> Fletcher(buffer[baseEnd:end]).
// When baseEnd == end the result is identical to fletcherChecksum.
export function fletcherChecksumExt(buffer: Uint8Array | number[], start: number, baseEnd: number,
                                    end: number, init1: number = 0, init2: number = 0): [number, number] {
    let byte1 = 0;
    let byte2 = 0;
    for (let i = start; i < baseEnd; i++) {
        byte1 = (byte1 + buffer[i]) & 0xFF;
        byte2 = (byte2 + byte1) & 0xFF;
    }
    byte1 = (byte1 + init1) & 0xFF;
    byte2 = (byte2 + byte1) & 0xFF;
    byte1 = (byte1 + init2) & 0xFF;
    byte2 = (byte2 + byte1) & 0xFF;
    for (let i = baseEnd; i < end; i++) {
        byte1 = (byte1 + buffer[i]) & 0xFF;
        byte2 = (byte2 + byte1) & 0xFF;
    }
    return [byte1, byte2];
}

// Extract an owned copy of buffer[start:end] as a Uint8Array.
// Avoids the boxed intermediate plain-Array that `new Uint8Array(Array.prototype.slice.call(...))`
// produces for a typed-array input: a typed array is copied directly via its own slice().
function copyPayload(buffer: Uint8Array | number[], start: number, end?: number): Uint8Array {
    if (buffer instanceof Uint8Array) {
        return Uint8Array.prototype.slice.call(buffer, start, end);
    }
    // number[] input: slice the array then build the typed array once.
    return new Uint8Array(end === undefined ? buffer.slice(start) : buffer.slice(start, end));
}

// Parser status indicating the reason a FrameMsgInfo is not valid
export enum FrameMsgStatus {
    None = 0,
    WaitingForStart = 1,
    Collecting = 2,
    CrcFailure = 3,
    SyncRecovery = 4
}

export interface FrameParserDiagnostics {
    cntCrcFailures: number;
    cntSyncRecoveries: number;
    cntFailedBytes: number;
    cntLenErrors: number;
    cntSeqGaps: number;
    /** Valid system messages (id-0 frames) received, whether delivered or hidden. */
    cntSystemFrames: number;
    /** Id-0 frames dropped because their SYS_MSG_ID is unknown or their length is outside the message's limits. */
    cntSystemRejected: number;
    /** Valid frames received (application frames and system messages, whether or not system messages are delivered). */
    cntValidFrames: number;
}

// Parse result interface
export interface FrameMsgInfo {
    valid: boolean;
    msgId: number;
    msgLen: number;
    msgData: Uint8Array;
    status: FrameMsgStatus;
    frameSize?: number;
    /**
     * Which payload layout the frame carries: true for the variable-length wire form
     * (profiles with a length field), false for the fixed _size form (minimal profiles),
     * undefined when unknown. Lets deserialize() avoid guessing from the length.
     */
    variableEncoding?: boolean;
    /** Sequence number, for profiles that carry one. */
    sequence?: number;
    /** Sender system id, for profiles that carry one. */
    systemId?: number;
    /** Sender component id, for profiles that carry one. */
    componentId?: number;
    /** Package id, for profiles with a package id (also the high byte of msgId). */
    packageId?: number;
    /**
     * True for a system message (an id-0 frame): msgId is then the system message id
     * (SYS_MSG_ID, see system-frames.ts) and msgData starts after that byte.
     */
    isSystem?: boolean;
    diagnostics?: FrameParserDiagnostics;
}

// Create default FrameMsgInfo
export function createFrameMsgInfo(): FrameMsgInfo {
    return {
        valid: false,
        msgId: 0,
        msgLen: 0,
        msgData: new Uint8Array(0),
        status: FrameMsgStatus.None,
        frameSize: 0
    };
}

// =============================================================================
// Frame Format Configuration
// =============================================================================

/**
 * Configuration interface for frame format parsers.
 * This allows code reuse through configuration instead of code generation.
 */
export interface FrameParserConfig {
    /** Name of the frame format (e.g., 'BasicDefault', 'TinyMinimal') */
    readonly name: string;
    /** Start byte values (0, 1, or 2 bytes) */
    readonly startBytes: readonly number[];
    /** Total header size in bytes */
    readonly headerSize: number;
    /** Total footer size in bytes (usually 0 or 2 for CRC) */
    readonly footerSize: number;
    /** Whether this format includes a length field */
    readonly hasLength: boolean;
    /** Number of bytes for length field (1 or 2) */
    readonly lengthBytes: number;
    /** Whether this format includes CRC */
    readonly hasCrc: boolean;
}

// =============================================================================
// Shared Payload Parsing Functions
// =============================================================================
// These functions handle payload validation/encoding independent of framing.
// Frame formats (Tiny/Basic) use these for the common parsing logic.

/**
 * Validate a payload with CRC (shared by Default, Extended, etc. payload types).
 */
export function validatePayloadWithCrc(
    buffer: Uint8Array | number[],
    headerSize: number,
    lengthBytes: number,
    crcStartOffset: number
): FrameMsgInfo {
    const result = createFrameMsgInfo();
    const footerSize = 2; // CRC is always 2 bytes
    const overhead = headerSize + footerSize;

    if (buffer.length < overhead) {
        return result;
    }

    const msgLength = buffer.length - overhead;

    // Calculate expected CRC range: from crcStartOffset to before the CRC bytes
    const crcDataLen = msgLength + 1 + lengthBytes; // msg_id (1) + lengthBytes + payload
    const ck = fletcherChecksum(buffer, crcStartOffset, crcStartOffset + crcDataLen);

    if (ck[0] === buffer[buffer.length - 2] && ck[1] === buffer[buffer.length - 1]) {
        result.valid = true;
        result.msgId = buffer[headerSize - 1]; // msg_id is last byte of header
        result.msgLen = msgLength;
        result.msgData = copyPayload(buffer, headerSize, buffer.length - footerSize);
    }

    return result;
}

/**
 * Validate a minimal payload (no CRC, no length field).
 */
export function validatePayloadMinimal(
    buffer: Uint8Array | number[],
    headerSize: number
): FrameMsgInfo {
    const result = createFrameMsgInfo();

    if (buffer.length < headerSize) {
        return result;
    }

    result.valid = true;
    result.msgId = buffer[headerSize - 1]; // msg_id is last byte of header
    result.msgLen = buffer.length - headerSize;
    result.msgData = copyPayload(buffer, headerSize);

    return result;
}

/**
 * Encode payload with length and CRC (modifies output array in place).
 */
export function encodePayloadWithCrc(
    output: number[],
    msgId: number,
    msg: Uint8Array | number[],
    lengthBytes: number,
    crcStartOffset: number
): void {
    // Add length field
    if (lengthBytes === 1) {
        output.push(msg.length & 0xFF);
    } else {
        output.push(msg.length & 0xFF);
        output.push((msg.length >> 8) & 0xFF);
    }

    // Add msg_id
    output.push(msgId);

    // Add payload
    for (let i = 0; i < msg.length; i++) {
        output.push(msg[i]);
    }

    // Calculate and add CRC
    const crcDataLen = msg.length + 1 + lengthBytes;
    const ck = fletcherChecksum(output, crcStartOffset, crcStartOffset + crcDataLen);
    output.push(ck[0]);
    output.push(ck[1]);
}

/**
 * Encode minimal payload (no length, no CRC).
 */
export function encodePayloadMinimal(
    output: number[],
    msgId: number,
    msg: Uint8Array | number[]
): void {
    output.push(msgId);
    for (let i = 0; i < msg.length; i++) {
        output.push(msg[i]);
    }
}

// =============================================================================
// Generic Frame Parser
// =============================================================================
// This class provides a reusable frame parser that can be configured
// for different frame formats, reducing code duplication.

/** Parser state enumeration */
export enum GenericParserState {
    LOOKING_FOR_START1 = 0,
    LOOKING_FOR_START2 = 1,
    GETTING_MSG_ID = 2,
    GETTING_LENGTH = 3,
    GETTING_PAYLOAD = 4
}

/**
 * Generic frame parser that works with any frame format configuration.
 * This class eliminates the need for separate parser classes per format.
 */
export class GenericFrameParser {
    readonly config: FrameParserConfig;

    private state: GenericParserState;
    private buffer: number[];
    private packetSize: number;
    private msgId: number;
    private msgLength: number;
    private lengthLo: number;
    private getMsgLength?: (msgId: number) => number | undefined;

    constructor(config: FrameParserConfig, getMsgLength?: (msgId: number) => number | undefined) {
        this.config = config;
        this.getMsgLength = getMsgLength;
        this.state = this.getInitialState();
        this.buffer = [];
        this.packetSize = 0;
        this.msgId = 0;
        this.msgLength = 0;
        this.lengthLo = 0;
    }

    private getInitialState(): GenericParserState {
        if (this.config.startBytes.length === 0) {
            return GenericParserState.GETTING_MSG_ID;
        } else {
            return GenericParserState.LOOKING_FOR_START1;
        }
    }

    reset(): void {
        this.state = this.getInitialState();
        this.buffer = [];
        this.packetSize = 0;
        this.msgId = 0;
        this.msgLength = 0;
        this.lengthLo = 0;
    }

    parseByte(byte: number): FrameMsgInfo {
        const result = createFrameMsgInfo();
        const startBytes = this.config.startBytes;
        const overhead = this.config.headerSize + this.config.footerSize;

        switch (this.state) {
            case GenericParserState.LOOKING_FOR_START1:
                if (byte === startBytes[0]) {
                    this.buffer = [byte];
                    if (startBytes.length > 1) {
                        this.state = GenericParserState.LOOKING_FOR_START2;
                    } else {
                        this.state = GenericParserState.GETTING_MSG_ID;
                    }
                }
                break;

            case GenericParserState.LOOKING_FOR_START2:
                if (byte === startBytes[1]) {
                    this.buffer.push(byte);
                    this.state = GenericParserState.GETTING_MSG_ID;
                } else if (byte === startBytes[0]) {
                    this.buffer = [byte];
                    // Stay in LOOKING_FOR_START2
                } else {
                    this.state = GenericParserState.LOOKING_FOR_START1;
                }
                break;

            case GenericParserState.GETTING_MSG_ID:
                this.buffer.push(byte);
                this.msgId = byte;
                if (this.config.hasLength) {
                    this.state = GenericParserState.GETTING_LENGTH;
                } else if (this.getMsgLength) {
                    const msgLen = this.getMsgLength(byte);
                    if (msgLen !== undefined) {
                        this.packetSize = overhead + msgLen;
                        this.state = GenericParserState.GETTING_PAYLOAD;
                    } else {
                        this.state = this.getInitialState();
                    }
                } else {
                    this.state = this.getInitialState();
                }
                break;

            case GenericParserState.GETTING_LENGTH:
                this.buffer.push(byte);
                if (this.config.lengthBytes === 1) {
                    this.msgLength = byte;
                    this.packetSize = overhead + this.msgLength;
                    this.state = GenericParserState.GETTING_PAYLOAD;
                } else {
                    // 2-byte length
                    if (this.buffer.length === startBytes.length + 2) {
                        this.lengthLo = byte;
                    } else {
                        this.msgLength = this.lengthLo | (byte << 8);
                        this.packetSize = overhead + this.msgLength;
                        this.state = GenericParserState.GETTING_PAYLOAD;
                    }
                }
                break;

            case GenericParserState.GETTING_PAYLOAD:
                this.buffer.push(byte);
                if (this.buffer.length >= this.packetSize) {
                    if (this.config.hasCrc) {
                        const validationResult = validatePayloadWithCrc(
                            this.buffer, this.config.headerSize, this.config.lengthBytes, startBytes.length);
                        if (validationResult.valid) {
                            result.valid = validationResult.valid;
                            result.msgId = validationResult.msgId;
                            result.msgLen = validationResult.msgLen;
                            result.msgData = validationResult.msgData;
                        }
                    } else {
                        const validationResult = validatePayloadMinimal(this.buffer, this.config.headerSize);
                        result.valid = validationResult.valid;
                        result.msgId = validationResult.msgId;
                        result.msgLen = validationResult.msgLen;
                        result.msgData = validationResult.msgData;
                    }
                    this.state = this.getInitialState();
                }
                break;
        }

        return result;
    }

    /**
     * Encode a message using this format
     */
    static encode(config: FrameParserConfig, msgId: number, msg: Uint8Array | number[]): Uint8Array {
        const output: number[] = [];

        // Add start bytes
        for (const startByte of config.startBytes) {
            output.push(startByte);
        }

        // Use appropriate payload encoding
        if (config.hasCrc) {
            encodePayloadWithCrc(output, msgId, msg, config.lengthBytes, config.startBytes.length);
        } else {
            encodePayloadMinimal(output, msgId, msg);
        }

        return new Uint8Array(output);
    }

    /**
     * Validate a complete packet buffer using this format
     */
    static validateFrame(config: FrameParserConfig, buffer: Uint8Array | number[]): FrameMsgInfo {
        const overhead = config.headerSize + config.footerSize;

        if (buffer.length < overhead) {
            return createFrameMsgInfo();
        }

        // Check start bytes
        for (let i = 0; i < config.startBytes.length; i++) {
            if (buffer[i] !== config.startBytes[i]) {
                return createFrameMsgInfo();
            }
        }

        // Validate payload
        if (config.hasCrc) {
            return validatePayloadWithCrc(buffer, config.headerSize, config.lengthBytes, config.startBytes.length);
        } else {
            return validatePayloadMinimal(buffer, config.headerSize);
        }
    }
}

/**
 * Create a typed frame parser class for a specific configuration.
 * This factory function provides type-safe wrappers around GenericFrameParser.
 */
export function createFrameParserClass(config: FrameParserConfig) {
    return class extends GenericFrameParser {
        // Static properties from config
        static readonly START_BYTES = config.startBytes;
        static readonly HEADER_SIZE = config.headerSize;
        static readonly FOOTER_SIZE = config.footerSize;
        static readonly OVERHEAD = config.headerSize + config.footerSize;
        static readonly HAS_LENGTH = config.hasLength;
        static readonly LENGTH_BYTES = config.lengthBytes;
        static readonly HAS_CRC = config.hasCrc;
        static readonly CONFIG = config;

        constructor(getMsgLength?: (msgId: number) => number | undefined) {
            super(config, getMsgLength);
        }

        static encodeMsg(msgId: number, msg: Uint8Array | number[]): Uint8Array {
            return GenericFrameParser.encode(config, msgId, msg);
        }

        static validatePacket(buffer: Uint8Array | number[]): FrameMsgInfo {
            return GenericFrameParser.validateFrame(config, buffer);
        }
    };
}
