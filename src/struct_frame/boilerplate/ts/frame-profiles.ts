/**
 * Frame Profiles - Pre-defined Header + Payload combinations for TypeScript
 *
 * This module provides ready-to-use encode/parse functions for the 5 standard profiles:
 * - ProfileStandard: Basic + Default (General serial/UART)
 * - ProfileSensor: Tiny + Minimal (Low-bandwidth sensors)
 * - ProfileIPC: None + Minimal (Trusted inter-process communication)
 * - ProfileBulk: Basic + Extended (Large data transfers with package namespacing)
 * - ProfileNetwork: Basic + ExtendedMultiSystemStream (Multi-system networked communication)
 *
 * This module builds on frame_headers and payload_types, composing profiles from
 * header + payload configurations (mirroring the C++ FrameProfiles.hpp structure).
 */

import {
    HeaderConfig,
    HEADER_NONE_CONFIG,
    HEADER_TINY_CONFIG,
    HEADER_BASIC_CONFIG,
    PAYLOAD_TYPE_BASE,
} from './frame-headers';
import {
    PayloadConfig,
    PAYLOAD_MINIMAL_CONFIG,
    PAYLOAD_DEFAULT_CONFIG,
    PAYLOAD_EXTENDED_CONFIG,
    PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG,
    payloadHeaderSize,
    payloadFooterSize,
} from './payload-types';
import {
    fletcherChecksum,
    fletcherChecksumExt,
    createFrameMsgInfo,
    FrameMsgInfo,
    FrameMsgStatus,
    FrameParserDiagnostics,
} from './frame-base';
import { MessageBase } from './struct-base';
import { systemMessageInfo } from './system-frames';

// =============================================================================
// Profile Configuration Interface
// =============================================================================

/**
 * Profile configuration - combines a HeaderConfig with a PayloadConfig.
 * Mirrors the C++ ProfileConfig template structure.
 */
export interface FrameProfileConfig {
    readonly name: string;
    readonly header: HeaderConfig;
    readonly payload: PayloadConfig;
    /** Computed start byte 1 (handles dynamic payload type encoding) */
    readonly startByte1: number;
    /** Computed start byte 2 (handles dynamic payload type encoding) */
    readonly startByte2: number;
}

export interface EncodeOptions {
    seq?: number;
    sysId?: number;
    compId?: number;
    pkgId?: number;
    magic1?: number;
    magic2?: number;
}

// =============================================================================
// Message Info Interface - Unified lookup for parsing
// =============================================================================

/**
 * Message info returned by the getMessageInfo callback.
 * Contains all information needed to parse a message by ID.
 */
export interface MessageInfo {
    /** Message size in bytes */
    size: number;
    /** Minimum valid serialized size in bytes (defaults to size for fixed messages) */
    minSize?: number;
    /** Whether this message uses variable-length wire encoding */
    isVariable?: boolean;
    /** Magic number 1 (added at end of CRC checksum calculation) */
    magic1: number;
    /** Magic number 2 (added at end of CRC checksum calculation) */
    magic2: number;
    /** Non-extension portion size (== size when no extensions) */
    baseSize?: number;
}

/**
 * Callback type for looking up message info by ID.
 * Returns MessageInfo if the message ID is known, undefined otherwise.
 */
export type GetMessageInfo = (msgId: number) => MessageInfo | undefined;

// =============================================================================
// Profile Helper Functions
// =============================================================================

/** Get the total header size for a profile (start bytes + payload header fields) */
export function profileHeaderSize(config: FrameProfileConfig): number {
    return config.header.numStartBytes + payloadHeaderSize(config.payload);
}

/** Get the footer size for a profile */
export function profileFooterSize(config: FrameProfileConfig): number {
    return payloadFooterSize(config.payload);
}

/** Get the total overhead for a profile (header + footer) */
export function profileOverhead(config: FrameProfileConfig): number {
    return profileHeaderSize(config) + profileFooterSize(config);
}

// =============================================================================
// Profile Configuration Factory
// =============================================================================

/**
 * Create a profile configuration from header and payload configs (a custom profile:
 * any header with any payload type). The payload type is folded into the start byte of a
 * Tiny header or the second start byte of a Basic header.
 */
export function createProfileConfig(
    name: string,
    header: HeaderConfig,
    payload: PayloadConfig
): FrameProfileConfig {
    // Compute start byte1 dynamically for Tiny header (single byte encodes payload type)
    const computedStartByte1 = header.encodesPayloadType && header.numStartBytes === 1
        ? PAYLOAD_TYPE_BASE + payload.payloadType
        : header.startByte1;

    // Compute start byte2 dynamically for headers that encode payload type
    const computedStartByte2 = header.encodesPayloadType && header.numStartBytes === 2
        ? PAYLOAD_TYPE_BASE + payload.payloadType
        : header.startByte2;

    return {
        name,
        header,
        payload,
        startByte1: computedStartByte1,
        startByte2: computedStartByte2,
    };
}

// =============================================================================
// Profile Configurations
// =============================================================================

/**
 * Profile Standard: Basic + Default
 * Frame: [0x90] [0x71] [LEN] [MSG_ID] [PAYLOAD] [CRC1] [CRC2]
 * 6 bytes overhead, 255 bytes max payload
 */
export const ProfileStandardConfig: FrameProfileConfig = createProfileConfig(
    'ProfileStandard',
    HEADER_BASIC_CONFIG,
    PAYLOAD_DEFAULT_CONFIG
);

/**
 * Profile Sensor: Tiny + Minimal
 * Frame: [0x70] [MSG_ID] [PAYLOAD]
 * 2 bytes overhead, no length field (requires getMsgLength callback)
 */
export const ProfileSensorConfig: FrameProfileConfig = createProfileConfig(
    'ProfileSensor',
    HEADER_TINY_CONFIG,
    PAYLOAD_MINIMAL_CONFIG
);

/**
 * Profile IPC: None + Minimal
 * Frame: [MSG_ID] [PAYLOAD]
 * 1 byte overhead, no start bytes (requires getMsgLength callback)
 */
export const ProfileIPCConfig: FrameProfileConfig = createProfileConfig(
    'ProfileIPC',
    HEADER_NONE_CONFIG,
    PAYLOAD_MINIMAL_CONFIG
);

/**
 * Profile Bulk: Basic + Extended
 * Frame: [0x90] [0x74] [LEN_LO] [LEN_HI] [PKG_ID] [MSG_ID] [PAYLOAD] [CRC1] [CRC2]
 * 8 bytes overhead, 64KB max payload
 */
export const ProfileBulkConfig: FrameProfileConfig = createProfileConfig(
    'ProfileBulk',
    HEADER_BASIC_CONFIG,
    PAYLOAD_EXTENDED_CONFIG
);

/**
 * Profile Network: Basic + ExtendedMultiSystemStream
 * Frame: [0x90] [0x78] [SEQ] [SYS_ID] [COMP_ID] [LEN_LO] [LEN_HI] [PKG_ID] [MSG_ID] [PAYLOAD] [CRC1] [CRC2]
 * 11 bytes overhead, 64KB max payload
 */
export const ProfileNetworkConfig: FrameProfileConfig = createProfileConfig(
    'ProfileNetwork',
    HEADER_BASIC_CONFIG,
    PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG
);

// =============================================================================
// Generic Encode/Parse Functions
// =============================================================================

/**
 * Encode a message object.
 * Automatically extracts msgId, payload, and magic numbers from the message.
 */
export function encodeMessage(
    config: FrameProfileConfig,
    msg: MessageBase,
    options: EncodeOptions = {}
): Uint8Array {
    const msgId = msg.getMsgId();
    
    if (msgId === undefined) {
        throw new Error('Message struct must have _msgid static property');
    }
    
    // Check if this is a variable message
    const isVariable = msg.isVariable?.() ?? false;
    
    // Get payload - use serialize() for all messages
    // serialize() returns variable-length data for variable messages,
    // and MAX_SIZE data for non-variable messages
    // Note: Minimal profiles (no length field) use MAX_SIZE even for variable messages
    // payload is read-only here (its bytes are bulk-copied into the frame via buffer.set
    // below), so we use the message's buffer/serialize output directly without an extra
    // defensive Uint8Array copy. The returned frame is always an independent allocation.
    let payload: Uint8Array;
    if (isVariable && config.payload.hasLength && typeof msg.serialize === 'function') {
        // Variable message with length field - serialize() returns only used bytes
        payload = msg.serialize();
    } else {
        // Non-variable message OR minimal profile - use full buffer
        payload = msg._buffer;
    }
    
    const magic1 = msg.getMagic1();
    const magic2 = msg.getMagic2();
    const { seq = 0, sysId = 0, compId = 0 } = options;
    
    // For extended profiles with pkg_id, split the 16-bit msgId into pkg_id and msg_id.
    // If pkgId is explicitly provided in options, use it; otherwise derive from high byte.
    let pkgIdValue: number;
    let msgIdValue: number;
    if (config.payload.hasPkgId) {
        pkgIdValue = options.pkgId ?? ((msgId >> 8) & 0xFF);
        msgIdValue = msgId & 0xFF;
    } else {
        pkgIdValue = options.pkgId ?? 0;
        msgIdValue = msgId;
        // This profile carries a 1-byte message id: never truncate a larger one.
        if (msgIdValue > 0xFF) {
            throw new RangeError(
                `message id ${msgIdValue} does not fit the 1-byte id of ${config.name}; ` +
                `use a profile with a package id (Bulk/Network)`);
        }
    }
    
    const payloadSize = payload.length;
    const headerSize = profileHeaderSize(config);
    const footerSize = profileFooterSize(config);
    const totalSize = headerSize + payloadSize + footerSize;

    const buffer = new Uint8Array(totalSize);
    let idx = 0;

    // Write start bytes
    if (config.header.numStartBytes >= 1) {
        buffer[idx++] = config.startByte1;
    }
    if (config.header.numStartBytes >= 2) {
        buffer[idx++] = config.startByte2;
    }

    const crcStart = idx;

    // Write optional fields before length
    if (config.payload.hasSeq) {
        buffer[idx++] = seq & 0xFF;
    }
    if (config.payload.hasSysId) {
        buffer[idx++] = sysId & 0xFF;
    }
    if (config.payload.hasCompId) {
        buffer[idx++] = compId & 0xFF;
    }

    // Write length field
    if (config.payload.hasLength) {
        if (config.payload.lengthBytes === 1) {
            buffer[idx++] = payloadSize & 0xFF;
        } else {
            buffer[idx++] = payloadSize & 0xFF;
            buffer[idx++] = (payloadSize >> 8) & 0xFF;
        }
    }

    // Write package ID if present
    if (config.payload.hasPkgId) {
        buffer[idx++] = pkgIdValue & 0xFF;
    }

    // Write message ID
    buffer[idx++] = msgIdValue & 0xFF;

    // Write payload
    buffer.set(payload, idx);
    idx += payloadSize;

    // Calculate and write CRC (extension-aware)
    const crcLen = idx - crcStart;
    const baseSize = (msg as any).getBaseSize?.() ?? payloadSize;
    let ck: [number, number];
    if (config.payload.hasLength && baseSize < payloadSize) {
        const baseEnd = crcStart + (crcLen - payloadSize) + baseSize;
        ck = fletcherChecksumExt(buffer, crcStart, baseEnd, crcStart + crcLen, magic1, magic2);
    } else {
        ck = fletcherChecksum(buffer, crcStart, crcStart + crcLen, magic1, magic2);
    }
    buffer[idx++] = ck[0];
    buffer[idx++] = ck[1];

    return buffer;
}

/**
 * Generic parse function for frames with CRC.
 * @param config Profile configuration
 * @param buffer Buffer containing frame data
 * @param getMessageInfo Optional callback to get message info (size and magic numbers)
 */
export function parseFrameWithCrc(
    config: FrameProfileConfig,
    buffer: Uint8Array,
    getMessageInfo?: GetMessageInfo
): FrameMsgInfo {
    const result = createFrameMsgInfo();
    const header = config.header;
    const payload = config.payload;
    const length = buffer.length;
    const headerSize = profileHeaderSize(config);
    const footerSize = profileFooterSize(config);

    if (length < headerSize + footerSize) {
        // Not enough bytes yet to even hold the header+footer
        result.status = FrameMsgStatus.Collecting;
        return result;
    }

    let idx = 0;

    // Verify start bytes. A mismatch means this position is not a frame start,
    // so report WaitingForStart to let buffer readers scan forward for a start byte.
    if (header.numStartBytes >= 1) {
        if (buffer[idx++] !== config.startByte1) {
            result.status = FrameMsgStatus.WaitingForStart;
            return result;
        }
    }
    if (header.numStartBytes >= 2) {
        if (buffer[idx++] !== config.startByte2) {
            result.status = FrameMsgStatus.WaitingForStart;
            return result;
        }
    }

    const crcStart = idx;

    // Optional fields before length
    const sequence = payload.hasSeq ? buffer[idx++] : undefined;
    const systemId = payload.hasSysId ? buffer[idx++] : undefined;
    const componentId = payload.hasCompId ? buffer[idx++] : undefined;

    // Read length field
    let msgLen = 0;
    if (payload.hasLength) {
        if (payload.lengthBytes === 1) {
            msgLen = buffer[idx++];
        } else {
            msgLen = buffer[idx] | (buffer[idx + 1] << 8);
            idx += 2;
        }
    }

    // Read message ID (16-bit: high byte is pkg_id when hasPkgId, low byte is msg_id)
    let msgId = 0;
    const packageId = payload.hasPkgId ? buffer[idx++] : undefined;
    if (packageId !== undefined) {
        msgId = packageId << 8;  // pkg_id (high byte)
    }
    msgId |= buffer[idx++];  // msg_id (low byte)

    // Verify total size
    const totalSize = headerSize + msgLen + footerSize;
    if (length < totalSize) {
        // Header parsed but payload/footer not fully received yet
        result.status = FrameMsgStatus.Collecting;
        return result;
    }

    // Message id 0 (package 0) carries a system message: the first payload byte is its
    // SYS_MSG_ID, which selects the magic bytes and the allowed length.
    let sysInfo: MessageInfo | undefined;
    if (msgId === 0) {
        sysInfo = msgLen >= 1 ? fittingSystemMessageInfo(buffer[headerSize], msgLen - 1) : undefined;
        if (sysInfo === undefined) {
            // Rejected: dropped whole (the length field keeps the framing aligned).
            result.isSystem = true;
            result.msgLen = msgLen;
            result.frameSize = totalSize;
            result.status = FrameMsgStatus.SyncRecovery;
            return result;
        }
    }

    // Verify CRC (extension-aware)
    const crcLen = totalSize - crcStart - footerSize;
    
    // Get magic numbers and base_size for this message type
    let magic1 = 0, magic2 = 0;
    let baseSize = msgLen;
    if (sysInfo !== undefined) {
        magic1 = sysInfo.magic1;
        magic2 = sysInfo.magic2;
    } else if (getMessageInfo) {
        const info = getMessageInfo(msgId);
        if (info) {
            magic1 = info.magic1;
            magic2 = info.magic2;
            baseSize = info.baseSize ?? msgLen;
        }
    }
    
    let ck: [number, number];
    if (payload.hasLength && baseSize < msgLen) {
        const baseEnd = crcStart + (crcLen - msgLen) + baseSize;
        ck = fletcherChecksumExt(buffer, crcStart, baseEnd, crcStart + crcLen, magic1, magic2);
    } else {
        ck = fletcherChecksum(buffer, crcStart, crcStart + crcLen, magic1, magic2);
    }
    if (ck[0] !== buffer[totalSize - 2] || ck[1] !== buffer[totalSize - 1]) {
        // A complete frame was found but failed CRC. Expose frameSize so callers
        // can skip this frame and continue scanning subsequent frames.
        result.status = FrameMsgStatus.CrcFailure;
        result.frameSize = totalSize;
        return result;
    }

    // Extract message data (a system message's starts after its SYS_MSG_ID byte)
    let dataStart = headerSize;
    if (sysInfo !== undefined) {
        result.isSystem = true;
        msgId = buffer[dataStart++];
        msgLen -= 1;
    }
    result.valid = true;
    result.variableEncoding = config.payload.hasLength;
    result.msgId = msgId;
    result.msgLen = msgLen;
    result.msgData = buffer.subarray(dataStart, dataStart + msgLen);
    result.frameSize = totalSize;
    if (sequence !== undefined) result.sequence = sequence;
    if (systemId !== undefined) result.systemId = systemId;
    if (componentId !== undefined) result.componentId = componentId;
    if (packageId !== undefined) result.packageId = packageId;
    if (result.isSystem) setSystemSenderDefaults(result);

    return result;
}

// =============================================================================
// System-message helpers shared by the readers
// =============================================================================

/** Index of the next byte in buf[begin:end] that can start a frame of `config`, or -1. */
function findStart(buf: Uint8Array, config: FrameProfileConfig, begin: number, end: number): number {
    const nxt = buf.indexOf(config.startByte1, begin);
    return nxt !== -1 && nxt < end ? nxt : -1;
}

/**
 * Info of system message `sysMsgId` when `size` bytes (fixed fields plus tail) fit it, else
 * undefined (unknown id, or a length outside the message's limits).
 */
function fittingSystemMessageInfo(sysMsgId: number, size: number): MessageInfo | undefined {
    const info = systemMessageInfo(sysMsgId);
    if (info === undefined || size < (info.minSize ?? info.size) || size > info.size) return undefined;
    return info;
}

/**
 * A system message always reports its header fields: 0 for those the profile lacks (the
 * sender (0, 0) is the node at the other end of the link).
 */
function setSystemSenderDefaults(result: FrameMsgInfo): void {
    result.sequence ??= 0;
    result.systemId ??= 0;
    result.componentId ??= 0;
    result.packageId ??= 0;
}

/** True when the complete header at the start of `frame` has message id 0 (package 0). */
function isSystemCandidate(config: FrameProfileConfig, frame: Uint8Array): boolean {
    const hs = profileHeaderSize(config);
    if (config.payload.hasPkgId) return frame[hs - 2] === 0 && frame[hs - 1] === 0;
    return frame[hs - 1] === 0;
}

function emptyDiagnostics(): ParserDiagnostics {
    return {
        cntCrcFailures: 0, cntSyncRecoveries: 0, cntFailedBytes: 0, cntLenErrors: 0, cntSeqGaps: 0,
        cntSystemFrames: 0, cntSystemRejected: 0, cntValidFrames: 0,
    };
}

/**
 * Generic parse function for minimal frames (application messages need the getMessageInfo
 * callback for their size; system messages, id 0, are sized from their SYS_MSG_ID).
 * @param config Profile configuration
 * @param buffer Buffer containing frame data
 * @param getMessageInfo Callback to get message info (size is required, magic numbers ignored for minimal frames)
 */
export function parseFrameMinimal(
    config: FrameProfileConfig,
    buffer: Uint8Array,
    getMessageInfo?: GetMessageInfo
): FrameMsgInfo {
    const result = createFrameMsgInfo();
    const header = config.header;
    const headerSize = profileHeaderSize(config);

    if (buffer.length < headerSize) {
        // Not enough bytes yet to even hold the header
        result.status = FrameMsgStatus.Collecting;
        return result;
    }

    let idx = 0;

    // Verify start bytes. A mismatch means this position is not a frame start,
    // so report WaitingForStart to let buffer readers scan forward for a start byte.
    if (header.numStartBytes >= 1) {
        if (buffer[idx++] !== config.startByte1) {
            result.status = FrameMsgStatus.WaitingForStart;
            return result;
        }
    }
    if (header.numStartBytes >= 2) {
        if (buffer[idx++] !== config.startByte2) {
            result.status = FrameMsgStatus.WaitingForStart;
            return result;
        }
    }

    // Read message ID
    let msgId = buffer[idx];
    let dataStart = headerSize;
    let msgLen: number;

    if (msgId === 0) {
        // A system message: the next byte is its SYS_MSG_ID, which gives the size. Without
        // a length field there is no tail: the payload is exactly the fixed fields.
        if (buffer.length < dataStart + 1) {
            result.status = FrameMsgStatus.Collecting;
            return result;
        }
        msgId = buffer[dataStart];
        const sysInfo = systemMessageInfo(msgId);
        result.isSystem = true;
        if (sysInfo === undefined) {
            result.status = FrameMsgStatus.WaitingForStart;
            return result;
        }
        msgLen = sysInfo.minSize ?? sysInfo.size;
        dataStart += 1;
    } else {
        // Get message length from callback. An unknown msg_id means this position
        // is not a frame start — report WaitingForStart so readers resync.
        const info = getMessageInfo ? getMessageInfo(msgId) : undefined;
        if (!info) {
            result.status = FrameMsgStatus.WaitingForStart;
            return result;
        }
        msgLen = info.size;
    }

    const totalSize = dataStart + msgLen;
    if (buffer.length < totalSize) {
        // Header parsed but payload not fully received yet
        result.status = FrameMsgStatus.Collecting;
        return result;
    }

    // Extract message data
    result.valid = true;
    result.variableEncoding = false;
    result.msgId = msgId;
    result.msgLen = msgLen;
    result.msgData = buffer.subarray(dataStart, totalSize);
    result.frameSize = totalSize;
    if (result.isSystem) setSystemSenderDefaults(result);

    return result;
}

// =============================================================================
// BufferReader - Iterate through multiple frames in a buffer
// =============================================================================

/**
 * BufferReader - Iterate through a buffer parsing multiple frames.
 *
 * Usage (tryNext continues past CRC-failed frames and stops only when the buffer is drained):
 *   const reader = new BufferReader(ProfileStandardConfig, buffer, getMessageInfo);
 *   let result: FrameMsgInfo | null;
 *   while ((result = reader.tryNext()) !== null) {
 *       if (result.valid) {
 *           // Process result.msgId, result.msgData, result.msgLen
 *       } // else result.status === FrameMsgStatus.CrcFailure — corrupt frame, already skipped
 *   }
 */
export class BufferReader {
    private config: FrameProfileConfig;
    private buffer: Uint8Array;
    private size: number;
    private _offset: number;
    private getMessageInfo?: GetMessageInfo;
    private readonly deliverSystemFrames: boolean;

    /**
     * @param deliverSystemFrames Return system messages (isSystem) instead of skipping them.
     */
    constructor(
        config: FrameProfileConfig,
        buffer: Uint8Array,
        getMessageInfo?: GetMessageInfo,
        deliverSystemFrames: boolean = false
    ) {
        this.config = config;
        this.buffer = buffer;
        this.size = buffer.length;
        this._offset = 0;
        this.getMessageInfo = getMessageInfo;
        this.deliverSystemFrames = deliverSystemFrames;
    }

    /**
     * Parse the next frame in the buffer.
     * Returns FrameMsgInfo with valid=true if successful, valid=false if no more frames.
     * System messages are returned (isSystem) only with deliverSystemFrames.
     */
    next(): FrameMsgInfo {
        let result: FrameMsgInfo;
        for (;;) {
            if (this._offset >= this.size) {
                return createFrameMsgInfo();
            }
            const remaining = this.buffer.subarray(this._offset);
            if (this.config.payload.hasCrc || this.config.payload.hasLength) {
                result = parseFrameWithCrc(this.config, remaining, this.getMessageInfo);
            } else {
                result = parseFrameMinimal(this.config, remaining, this.getMessageInfo);
            }
            if (!(result.valid && result.isSystem && !this.deliverSystemFrames)) break;
            this._offset += result.frameSize!;  // a hidden system message
        }

        if ((result.frameSize ?? 0) > 0) {
            // Advance past complete frames (valid, CRC-failed, or a rejected system message)
            this._offset += result.frameSize!;
        } else if (result.status === FrameMsgStatus.WaitingForStart) {
            // Head byte is not a frame start — scan forward to the next start byte,
            // reporting SyncRecovery so tryNext() keeps advancing.
            const oldOffset = this._offset;
            if (this.config.header.numStartBytes >= 1) {
                const nxt = findStart(this.buffer, this.config, this._offset + 1, this.size);
                this._offset = nxt !== -1 ? nxt : this.size;
            } else {
                // No start bytes (e.g. IPC profile): advance one byte and retry so a
                // single unknown msg_id doesn't discard the rest of the buffer.
                this._offset += 1;
            }
            result.status = FrameMsgStatus.SyncRecovery;
            result.frameSize = this._offset - oldOffset;
        }
        // Collecting: leave offset unchanged — trailing partial frame (normal end-of-buffer)

        return result;
    }

    /** Reset the reader to the beginning of the buffer. */
    reset(): void {
        this._offset = 0;
    }

    /** Get the current offset in the buffer. */
    get offset(): number {
        return this._offset;
    }

    /** Get the remaining bytes in the buffer. */
    get remaining(): number {
        return Math.max(0, this.size - this._offset);
    }

    /** Check if there are more bytes to parse. */
    hasMore(): boolean {
        return this._offset < this.size;
    }

    /**
     * Drain-loop primitive. Returns the next event (a valid frame, or a surfaced CRC failure
     * with status===CrcFailure) while the reader can advance, or null once the buffer is drained:
     *
     *   let r: FrameMsgInfo | null;
     *   while ((r = reader.tryNext()) !== null) {
     *       if (r.valid) handle(r);  // else r.status === FrameMsgStatus.CrcFailure
     *   }
     */
    tryNext(): FrameMsgInfo | null {
        const result = this.next();
        return (result.valid || (result.frameSize ?? 0) > 0) ? result : null;
    }
}

// =============================================================================
// BufferWriter - Encode multiple frames with automatic offset tracking
// =============================================================================

/**
 * BufferWriter - Encode multiple frames into a buffer with automatic offset tracking.
 *
 * Usage:
 *   const writer = new BufferWriter(ProfileStandardConfig, 1024);
 *   writer.write(msg1);  // msg1 is a struct instance with _msgid and _buffer
 *   writer.write(msg2);
 *   const encodedData = writer.data();
 *   const totalBytes = writer.size;
 *
 * For profiles with extra header fields:
 *   const writer = new BufferWriter(ProfileNetworkConfig, 1024);
 *   writer.write(msg, { seq: 1, sysId: 1, compId: 1 });
 */
export class BufferWriter {
    private config: FrameProfileConfig;
    private capacity: number;
    private buffer: Uint8Array;
    private _offset: number;

    constructor(config: FrameProfileConfig, capacity: number) {
        this.config = config;
        this.capacity = capacity;
        this.buffer = new Uint8Array(capacity);
        this._offset = 0;
    }

    /**
     * Write a message to the buffer.
     * The message must be a MessageBase instance (generated struct class).
     * Magic numbers for checksum are automatically extracted from the message class
     * if _magic1/_magic2 static properties are present.
     * Returns the number of bytes written, or 0 on failure.
     */
    write(msg: MessageBase, options: EncodeOptions = {}): number {
        const encoded = encodeMessage(this.config, msg, options);

        const written = encoded.length;
        if (this._offset + written > this.capacity) {
            return 0;
        }

        this.buffer.set(encoded, this._offset);
        this._offset += written;
        return written;
    }

    /** Reset the writer to the beginning of the buffer. */
    reset(): void {
        this._offset = 0;
    }

    /** Get the total number of bytes written. */
    get size(): number {
        return this._offset;
    }

    /** Get the remaining capacity in the buffer. */
    get remaining(): number {
        return Math.max(0, this.capacity - this._offset);
    }

    /** Get the written data as a new Uint8Array. */
    data(): Uint8Array {
        return this.buffer.slice(0, this._offset);
    }
}

// =============================================================================
// AccumulatingReader - Unified parser for buffer and byte-by-byte streaming
// =============================================================================

/** Parser state for streaming mode */
export enum AccumulatingReaderState {
    IDLE = 0,
    LOOKING_FOR_START1 = 1,
    LOOKING_FOR_START2 = 2,
    COLLECTING_HEADER = 3,
    COLLECTING_PAYLOAD = 4,
    BUFFER_MODE = 5
}

/**
 * Diagnostic counters for the AccumulatingReader (stream mode).
 *
 * All counters accumulate over the reader's lifetime. Call resetDiagnostics()
 * to clear them.
 *
 * - cntCrcFailures:   Complete frames received with a bad CRC.
 *                     Indicates noise or corruption on the line.
 * - cntSyncRecoveries: Times the parser discarded bytes and re-searched for a
 *                     frame start. Indicates lost bytes or buffer overflows.
 * - cntFailedBytes:    Total bytes discarded when failures forced the parser
 *                     to restart searching for frame start.
 * - cntLenErrors:     Frames where the header length field does not match the
 *                     expected message-struct size from getMessageInfo().
 *                     Vital for detecting mismatched definitions on profiles
 *                     that carry an explicit length.
 * - cntSeqGaps:       Sequence-number gaps. Only incremented on profiles that
 *                     carry a sequence field (e.g. ProfileNetwork). System
 *                     messages share the sequence space of application frames.
 *                     Indicates dropped packets.
 * - cntSystemFrames:  Valid system messages (id-0 frames), delivered or hidden.
 * - cntSystemRejected: Id-0 frames dropped because their SYS_MSG_ID is unknown or
 *                     their length is outside the message's limits.
 * - cntValidFrames:   Valid frames received (application frames and system
 *                     messages, whether or not system messages are delivered).
 */
export type ParserDiagnostics = FrameParserDiagnostics;

/**
 * AccumulatingReader - Unified parser for buffer and byte-by-byte streaming input.
 *
 * Handles partial messages across buffer boundaries and supports both:
 * - Buffer mode: addData() for processing chunks of data
 * - Stream mode: pushByte() for byte-by-byte processing (e.g., UART)
 *
 * Buffer mode usage (tryNext drains past CRC errors and stops only when no more data can be
 * produced; hasPartial() then distinguishes "drained" from "waiting for more data"):
 *   const reader = new AccumulatingReader(ProfileStandardConfig, getMessageInfo);
 *   reader.addData(chunk1);
 *   let result: FrameMsgInfo | null;
 *   while ((result = reader.tryNext()) !== null) {
 *       if (result.valid) {
 *           // Process complete message
 *       } // else result.status === FrameMsgStatus.CrcFailure — corrupt frame, already skipped
 *   }
 *   if (reader.hasPartial()) { /* incomplete frame buffered; feed more via addData() *\/ }
 *
 * Stream mode usage:
 *   const reader = new AccumulatingReader(ProfileStandardConfig, getMessageInfo);
 *   while (receiving) {
 *       const byte = readByte();
 *       const result = reader.pushByte(byte);
 *       if (result.valid) {
 *           // Process complete message
 *       }
 *   }
 */
export class AccumulatingReader {
    private config: FrameProfileConfig;
    private getMessageInfo?: GetMessageInfo;
    private bufferSize: number;
    // Cached per-profile constants so the per-byte push path doesn't recompute
    // them on every call.
    private readonly headerSize: number;
    private readonly footerSize: number;

    // Internal buffer for partial messages
    private internalBuffer: Uint8Array;
    private internalDataLen: number;
    // How many bytes from the current buffer were appended into the internal
    // buffer by addData(). Used to advance currentOffset correctly after a
    // cross-chunk frame completes.
    private bytesAppendedToInternal: number;
    private expectedFrameSize: number;
    private _state: AccumulatingReaderState;

    // Buffer mode state
    private currentBuffer: Uint8Array | null;
    private currentSize: number;
    private currentOffset: number;

    // Diagnostic counters (stream mode)
    private _diagnostics: ParserDiagnostics;
    private _lastSeq: number | null;

    // System messages are id-0 frames of this profile; they share its sequence space.
    private readonly deliverSystemFrames: boolean;

    /**
     * @param deliverSystemFrames Return system messages (isSystem) instead of only counting
     *     them (cntSystemFrames).
     */
    constructor(
        config: FrameProfileConfig,
        getMessageInfo?: GetMessageInfo,
        bufferSize: number = 1024,
        deliverSystemFrames: boolean = false
    ) {
        this.config = config;
        this.getMessageInfo = getMessageInfo;
        this.bufferSize = bufferSize;
        this.headerSize = profileHeaderSize(config);
        this.footerSize = profileFooterSize(config);

        this.internalBuffer = new Uint8Array(bufferSize);
        this.internalDataLen = 0;
        this.bytesAppendedToInternal = 0;
        this.expectedFrameSize = 0;
        this._state = AccumulatingReaderState.IDLE;

        this.currentBuffer = null;
        this.currentSize = 0;
        this.currentOffset = 0;

        this._diagnostics = emptyDiagnostics();
        this._lastSeq = null;

        this.deliverSystemFrames = deliverSystemFrames;
    }

    private countSystemFrame(_result: FrameMsgInfo): void {
        this._diagnostics.cntSystemFrames++;
    }

    /**
     * Count a complete frame that is skipped whole: a CRC failure, or a rejected system
     * message (unknown SYS_MSG_ID or a length outside its limits).
     */
    private countDroppedFrame(result: FrameMsgInfo): void {
        if (result.isSystem && result.status === FrameMsgStatus.SyncRecovery) {
            this._diagnostics.cntSystemRejected++;
        } else if (this.config.payload.hasCrc) {
            this._diagnostics.cntCrcFailures++;
        }
        this._diagnostics.cntFailedBytes += result.frameSize!;
        this._diagnostics.cntSyncRecoveries++;
    }

    private findStart(buf: Uint8Array, begin: number, end: number): number {
        return findStart(buf, this.config, begin, end);
    }

    // =========================================================================
    // Buffer Mode API
    // =========================================================================

    /**
     * Add a new buffer of data to process.
     */
    addData(buffer: Uint8Array): void {
        this.currentBuffer = buffer;
        this.currentSize = buffer.length;
        this.currentOffset = 0;
        this._state = AccumulatingReaderState.BUFFER_MODE;
        this.bytesAppendedToInternal = 0;

        // If we have partial data in internal buffer, append as much as fits to
        // try to complete it (the remainder stays in the current buffer).
        if (this.internalDataLen > 0) {
            const spaceAvailable = this.bufferSize - this.internalDataLen;
            const bytesToCopy = Math.min(buffer.length, spaceAvailable);
            if (bytesToCopy > 0) {
                this.internalBuffer.set(buffer.subarray(0, bytesToCopy), this.internalDataLen);
                this.internalDataLen += bytesToCopy;
            }
            this.bytesAppendedToInternal = bytesToCopy;
        }
    }

    /**
     * Parse the next frame (buffer mode).
     * System messages are returned (isSystem) only when the reader was created with
     * deliverSystemFrames; otherwise they are counted and skipped.
     */
    next(): FrameMsgInfo {
        for (;;) {
            const result = this.nextFrame();
            if (result.valid) {
                this._diagnostics.cntValidFrames++;
                if (result.isSystem) {
                    this.countSystemFrame(result);
                    if (!this.deliverSystemFrames) continue;
                }
                result.diagnostics = { ...this._diagnostics };
            }
            return result;
        }
    }

    private nextFrame(): FrameMsgInfo {
        if (this._state !== AccumulatingReaderState.BUFFER_MODE) {
            return this.withDiagnostics(createFrameMsgInfo());
        }

        // Full-wedge escape: new data arrived but nothing could be appended
        // because the internal buffer is full. The buffered bytes can never
        // complete — discard them so parsing continues from the current buffer
        // instead of stalling forever.
        if (this.internalDataLen > 0 && this.currentOffset === 0 &&
            this.bytesAppendedToInternal === 0 && this.currentSize > this.currentOffset) {
            this._diagnostics.cntSyncRecoveries++;
            this._diagnostics.cntFailedBytes += this.internalDataLen;
            this.internalDataLen = 0;
            this.expectedFrameSize = 0;
            // fall through to current-buffer parsing below
        }

        // First, try to complete a partial message from the internal buffer
        if (this.internalDataLen > 0 && this.currentOffset === 0) {
            const internalBytes = this.internalBuffer.subarray(0, this.internalDataLen);
            const result = this.parseBuffer(internalBytes);
            // Bytes already in the internal buffer before this addData() appended to it
            const partialLen = this.internalDataLen - this.bytesAppendedToInternal;

            if (result.valid) {
                result.msgData = result.msgData.slice(); // own copy — internalBuffer is reused
                this.recordFrameDiagnostics(this.internalBuffer, true);
                const frameSize = result.frameSize!;
                const bytesFromCurrent = frameSize > partialLen ? frameSize - partialLen : 0;
                this.currentOffset = bytesFromCurrent;

                this.internalDataLen = 0;
                this.bytesAppendedToInternal = 0;
                this.expectedFrameSize = 0;

                return this.withDiagnostics(result);
            }

            if ((result.frameSize ?? 0) > 0) {
                // A complete-but-invalid frame (CRC failure, rejected system message) was
                // assembled across chunks. Surface it (frameSize set) and advance past it,
                // mirroring the valid-frame path so subsequent frames are read from the
                // current buffer.
                this.countDroppedFrame(result);
                this.recordFrameDiagnostics(this.internalBuffer, false);
                const bytesFromCurrent = result.frameSize! > partialLen ? result.frameSize! - partialLen : 0;
                this.currentOffset = bytesFromCurrent;
                this.internalDataLen = 0;
                this.bytesAppendedToInternal = 0;
                this.expectedFrameSize = 0;
                return this.withDiagnostics(result);
            }

            // Garbage prefix saved as a partial (WaitingForStart), or a frame
            // that can never complete because its claimed size exceeds the
            // internal buffer (still collecting with the buffer full): resync
            // inside the internal buffer instead of waiting forever.
            if (result.status === FrameMsgStatus.WaitingForStart ||
                this.internalDataLen >= this.bufferSize ||
                this.claimsOversizeFrame(internalBytes)) {
                let discard = this.internalDataLen;
                if (result.isSystem && result.status === FrameMsgStatus.WaitingForStart) {
                    this._diagnostics.cntSystemRejected++;
                }
                if (this.config.header.numStartBytes >= 1) {
                    const nxt = this.findStart(internalBytes, 1, internalBytes.length);
                    if (nxt !== -1) {
                        discard = nxt;
                    }
                } else {
                    // No start bytes (e.g. IPC): advance one byte and retry.
                    discard = 1;
                }
                this._diagnostics.cntSyncRecoveries++;
                this._diagnostics.cntFailedBytes += discard;
                if (discard >= partialLen) {
                    // Nothing from earlier buffers is left: the rest of the internal buffer
                    // is a copy of the current buffer from (discard - partialLen) on, so
                    // continue there. (Keeping the copy would lose track of where a frame
                    // completed from it ends in the current buffer.)
                    this.currentOffset = discard - partialLen;
                    this.internalDataLen = 0;
                    this.bytesAppendedToInternal = 0;
                } else {
                    const keep = this.internalDataLen - discard;
                    this.internalBuffer.copyWithin(0, discard, this.internalDataLen);
                    this.internalDataLen = keep;
                }
                const r = createFrameMsgInfo();
                r.status = FrameMsgStatus.SyncRecovery;
                r.frameSize = discard;
                return this.withDiagnostics(r);
            }

            // Still not enough data for a complete message — wait for next addData()
            return this.withDiagnostics(createFrameMsgInfo());
        }

        // Parse from current buffer
        if (this.currentBuffer === null || this.currentOffset >= this.currentSize) {
            return this.withDiagnostics(createFrameMsgInfo());
        }

        const remaining = this.currentBuffer.subarray(this.currentOffset);
        const result = this.parseBuffer(remaining);

        if (result.valid) {
            this.recordFrameDiagnostics(remaining, true);
            this.currentOffset += result.frameSize!;
            return this.withDiagnostics(result);
        }

        if ((result.frameSize ?? 0) > 0) {
            // Complete frame with bad CRC (or a rejected system message): skip it and keep
            // scanning remaining data.
            this.countDroppedFrame(result);
            this.recordFrameDiagnostics(remaining, false);
            this.currentOffset += result.frameSize!;
            return this.withDiagnostics(result);
        }

        if (result.status === FrameMsgStatus.WaitingForStart) {
            // Head byte is not a frame start — scan forward to the next start byte,
            // reporting SyncRecovery with frameSize=bytes skipped so tryNext() keeps draining.
            const oldOffset = this.currentOffset;
            if (result.isSystem) {
                this._diagnostics.cntSystemRejected++;
            }
            if (this.config.header.numStartBytes >= 1) {
                const nxt = this.findStart(this.currentBuffer, this.currentOffset + 1, this.currentSize);
                this.currentOffset = nxt !== -1 ? nxt : this.currentSize;
            } else {
                // No start bytes (e.g. IPC profile): advance one byte and retry so a
                // single unknown msg_id doesn't discard the rest of the buffer.
                this.currentOffset += 1;
            }
            const skipped = this.currentOffset - oldOffset;
            this._diagnostics.cntFailedBytes += skipped;
            this._diagnostics.cntSyncRecoveries++;
            const r = createFrameMsgInfo();
            r.status = FrameMsgStatus.SyncRecovery;
            r.frameSize = skipped;
            return this.withDiagnostics(r);
        }

        // A header that claims a frame larger than the internal buffer can never complete:
        // resync past its start byte now rather than buffering good data behind it.
        if (this.config.header.numStartBytes >= 1 && this.claimsOversizeFrame(remaining)) {
            const oldOffset = this.currentOffset;
            const nxt = this.findStart(this.currentBuffer, this.currentOffset + 1, this.currentSize);
            this.currentOffset = nxt !== -1 ? nxt : this.currentSize;
            const skipped = this.currentOffset - oldOffset;
            this._diagnostics.cntFailedBytes += skipped;
            this._diagnostics.cntSyncRecoveries++;
            const r = createFrameMsgInfo();
            r.status = FrameMsgStatus.SyncRecovery;
            r.frameSize = skipped;
            return this.withDiagnostics(r);
        }

        // Collecting — save the trailing partial frame for the next addData() call
        const remainingLen = this.currentSize - this.currentOffset;
        if (remainingLen > 0 && remainingLen < this.bufferSize && result.status === FrameMsgStatus.Collecting) {
            this.internalBuffer.set(remaining, 0);
            this.internalDataLen = remainingLen;
            this.currentOffset = this.currentSize;
        }

        return this.withDiagnostics(createFrameMsgInfo());
    }

    /**
     * Drain-loop primitive (buffer mode). Returns the next event while the reader can make
     * forward progress, or null when it is drained or waiting for more data. Use hasPartial()
     * to tell those apart. A non-null result is either a valid frame (valid===true) or a
     * surfaced CRC failure (status===CrcFailure); either way the reader has advanced.
     *
     *   let r: FrameMsgInfo | null;
     *   while ((r = reader.tryNext()) !== null) {
     *       if (r.valid) handle(r);
     *       // else r.status === FrameMsgStatus.CrcFailure — optional logging
     *   }
     *   if (reader.hasPartial()) { /* waiting for more data *\/ }
     */
    tryNext(): FrameMsgInfo | null {
        const result = this.next();
        return (result.valid || (result.frameSize ?? 0) > 0) ? result : null;
    }

    // =========================================================================
    // Stream Mode API
    // =========================================================================

    /**
     * Push a single byte for parsing (stream mode).
     * System messages are returned (isSystem) only with deliverSystemFrames.
     */
    pushByte(byte: number): FrameMsgInfo {
        const result = this.pushByteInner(byte);
        if (result.valid) {
            this._diagnostics.cntValidFrames++;
            if (result.isSystem) {
                this.countSystemFrame(result);
                if (!this.deliverSystemFrames) {
                    const hidden = createFrameMsgInfo();
                    hidden.status = FrameMsgStatus.WaitingForStart;
                    return this.withDiagnostics(hidden);
                }
            }
            result.diagnostics = { ...this._diagnostics };
        }
        return result;
    }

    private pushByteInner(byte: number): FrameMsgInfo {
        // Initialize state on first byte if idle
        if (this._state === AccumulatingReaderState.IDLE || this._state === AccumulatingReaderState.BUFFER_MODE) {
            this._state = AccumulatingReaderState.LOOKING_FOR_START1;
            this.internalDataLen = 0;
            this.expectedFrameSize = 0;
        }

        switch (this._state) {
            case AccumulatingReaderState.LOOKING_FOR_START1:
                return this.handleLookingForStart1(byte);
            case AccumulatingReaderState.LOOKING_FOR_START2:
                return this.handleLookingForStart2(byte);
            case AccumulatingReaderState.COLLECTING_HEADER:
                return this.handleCollectingHeader(byte);
            case AccumulatingReaderState.COLLECTING_PAYLOAD:
                return this.handleCollectingPayload(byte);
            default:
                this._state = AccumulatingReaderState.LOOKING_FOR_START1;
                return this.withDiagnostics(createFrameMsgInfo());
        }
    }

    private handleLookingForStart1(byte: number): FrameMsgInfo {
        if (this.config.header.numStartBytes === 0) {
            this.internalBuffer[0] = byte;
            this.internalDataLen = 1;

            if (!this.config.payload.hasLength && !this.config.payload.hasCrc) {
                return this.handleMinimalMsgId(byte);
            } else {
                this._state = AccumulatingReaderState.COLLECTING_HEADER;
            }
        } else {
            if (byte === this.config.startByte1) {
                this.internalBuffer[0] = byte;
                this.internalDataLen = 1;

                if (this.config.header.numStartBytes === 1) {
                    this._state = AccumulatingReaderState.COLLECTING_HEADER;
                } else {
                    this._state = AccumulatingReaderState.LOOKING_FOR_START2;
                }
            }
        }
        const r = createFrameMsgInfo();
        r.status = (this._state === AccumulatingReaderState.LOOKING_FOR_START1)
            ? FrameMsgStatus.WaitingForStart
            : FrameMsgStatus.Collecting;
        return this.withDiagnostics(r);
    }

    private handleLookingForStart2(byte: number): FrameMsgInfo {
        if (byte === this.config.startByte2) {
            this.internalBuffer[this.internalDataLen++] = byte;
            this._state = AccumulatingReaderState.COLLECTING_HEADER;
        } else if (byte === this.config.startByte1) {
            this.internalBuffer[0] = byte;
            this.internalDataLen = 1;
        } else {
            this._diagnostics.cntFailedBytes += this.internalDataLen + 1;
            this._diagnostics.cntSyncRecoveries++;
            this._state = AccumulatingReaderState.LOOKING_FOR_START1;
            this.internalDataLen = 0;
            const r = createFrameMsgInfo();
            r.status = FrameMsgStatus.SyncRecovery;
            return this.withDiagnostics(r);
        }
        const r = createFrameMsgInfo();
        r.status = FrameMsgStatus.Collecting;
        return this.withDiagnostics(r);
    }

    private handleCollectingHeader(byte: number): FrameMsgInfo {
        if (this.internalDataLen >= this.bufferSize) {
            this._diagnostics.cntFailedBytes += this.internalDataLen + 1;
            this._diagnostics.cntSyncRecoveries++;
            this._state = AccumulatingReaderState.LOOKING_FOR_START1;
            this.internalDataLen = 0;
            const r = createFrameMsgInfo(); r.status = FrameMsgStatus.SyncRecovery; return this.withDiagnostics(r);
        }

        this.internalBuffer[this.internalDataLen++] = byte;
        const cfg = this.config;
        const headerSize = this.headerSize;
        const footerSize = this.footerSize;

        if (this.internalDataLen >= headerSize) {
            if (!cfg.payload.hasLength && !cfg.payload.hasCrc) {
                return this.sizeMinimalFrame();
            }

            let lenOffset = cfg.header.numStartBytes;
            if (cfg.payload.hasSeq) lenOffset++;
            if (cfg.payload.hasSysId) lenOffset++;
            if (cfg.payload.hasCompId) lenOffset++;

            let payloadLen = 0;
            if (cfg.payload.hasLength) {
                if (cfg.payload.lengthBytes === 1) {
                    payloadLen = this.internalBuffer[lenOffset];
                } else {
                    payloadLen = this.internalBuffer[lenOffset] | (this.internalBuffer[lenOffset + 1] << 8);
                }
            }

            // Check for length mismatch against expected message struct size. A system
            // message's length is checked once it is complete (cntSystemRejected).
            if (cfg.payload.hasLength && this.getMessageInfo && !isSystemCandidate(cfg, this.internalBuffer)) {
                let fullMsgId = 0;
                if (cfg.payload.hasPkgId) {
                    fullMsgId = (this.internalBuffer[headerSize - 2] << 8);
                }
                fullMsgId |= this.internalBuffer[headerSize - 1];
                const info = this.getMessageInfo(fullMsgId);
                if (info !== undefined) {
                    const minSize = info.minSize ?? (info.isVariable ? 0 : info.size);
                    if (payloadLen > info.size || payloadLen < minSize) {
                        this._diagnostics.cntLenErrors++;
                    }
                }
            }

            this.expectedFrameSize = headerSize + payloadLen + footerSize;

            if (this.expectedFrameSize > this.bufferSize) {
                return this.resync();
            }

            if (this.internalDataLen >= this.expectedFrameSize) {
                return this.withDiagnostics(this.validateAndReturn());
            }

            this._state = AccumulatingReaderState.COLLECTING_PAYLOAD;
        }

        const r = createFrameMsgInfo();
        r.status = FrameMsgStatus.Collecting;
        return this.withDiagnostics(r);
    }

    /** Discard the frame being collected and look for the next start (stream mode). */
    private resync(): FrameMsgInfo {
        this._diagnostics.cntFailedBytes += this.internalDataLen;
        this._diagnostics.cntSyncRecoveries++;
        this._state = AccumulatingReaderState.LOOKING_FOR_START1;
        this.internalDataLen = 0;
        const r = createFrameMsgInfo();
        r.status = FrameMsgStatus.SyncRecovery;
        return this.withDiagnostics(r);
    }

    private handleCollectingPayload(byte: number): FrameMsgInfo {
        if (this.internalDataLen >= this.bufferSize) {
            this._diagnostics.cntFailedBytes += this.internalDataLen + 1;
            this._diagnostics.cntSyncRecoveries++;
            this._state = AccumulatingReaderState.LOOKING_FOR_START1;
            this.internalDataLen = 0;
            const r = createFrameMsgInfo(); r.status = FrameMsgStatus.SyncRecovery; return this.withDiagnostics(r);
        }

        this.internalBuffer[this.internalDataLen++] = byte;

        if (this.internalDataLen >= this.expectedFrameSize) {
            return this.withDiagnostics(this.validateAndReturn());
        }

        const r = createFrameMsgInfo();
        r.status = FrameMsgStatus.Collecting;
        return this.withDiagnostics(r);
    }

    /** Handle the msg id byte of a minimal profile without start bytes (IPC). */
    private handleMinimalMsgId(_msgId: number): FrameMsgInfo {
        return this.sizeMinimalFrame();
    }

    /**
     * Size the frame of a minimal profile once its message id is in. Message id 0 is a
     * system message: one more byte (SYS_MSG_ID) gives the size (its fixed fields; without a
     * length field there is no tail).
     */
    private sizeMinimalFrame(): FrameMsgInfo {
        const hs = this.headerSize;
        const msgId = this.internalBuffer[hs - 1];
        let msgLen: number;
        if (msgId === 0) {
            if (this.internalDataLen < hs + 1) {
                this._state = AccumulatingReaderState.COLLECTING_HEADER;
                const r = createFrameMsgInfo();
                r.status = FrameMsgStatus.Collecting;
                return this.withDiagnostics(r);
            }
            const info = systemMessageInfo(this.internalBuffer[hs]);
            if (info === undefined) {
                this._diagnostics.cntSystemRejected++;
                return this.resync();
            }
            msgLen = 1 + (info.minSize ?? info.size);
        } else {
            const info = this.getMessageInfo ? this.getMessageInfo(msgId) : undefined;
            if (info === undefined) {
                return this.resync();
            }
            msgLen = info.size;
        }

        this.expectedFrameSize = hs + msgLen;
        if (this.expectedFrameSize > this.bufferSize) {
            return this.resync();
        }
        if (this.internalDataLen >= this.expectedFrameSize) {
            return this.validateAndReturn();  // zero-length message
        }
        this._state = AccumulatingReaderState.COLLECTING_PAYLOAD;
        const r = createFrameMsgInfo();
        r.status = FrameMsgStatus.Collecting;
        return this.withDiagnostics(r);
    }

    private validateAndReturn(): FrameMsgInfo {
        const internalBytes = this.internalBuffer.subarray(0, this.internalDataLen);
        const result = this.parseBuffer(internalBytes);

        this._state = AccumulatingReaderState.LOOKING_FOR_START1;
        this.internalDataLen = 0;
        this.expectedFrameSize = 0;

        if (result.valid) {
            result.msgData = result.msgData.slice(); // own copy — internalBuffer is reused
            // Check for sequence gap on profiles that carry a sequence number. System
            // messages share the sequence space of application frames.
            if (this.config.payload.hasSeq) {
                const seq = result.sequence ?? 0;
                if (this._lastSeq !== null) {
                    const expectedSeq = (this._lastSeq + 1) & 0xFF;
                    if (seq !== expectedSeq) {
                        this._diagnostics.cntSeqGaps++;
                    }
                }
                this._lastSeq = seq;
            }
        } else {
            // Invalid frame — a CRC failure or a rejected system message
            if (result.isSystem && result.status === FrameMsgStatus.SyncRecovery) {
                // keep SyncRecovery: counted as cntSystemRejected
            } else if (this.config.payload.hasCrc) {
                result.status = FrameMsgStatus.CrcFailure;
            } else {
                result.status = FrameMsgStatus.SyncRecovery;
            }
            if ((result.frameSize ?? 0) === 0) result.frameSize = internalBytes.length;
            this.countDroppedFrame(result);
        }

        return this.withDiagnostics(result);
    }

    /**
     * True when the header at the start of `data` claims a frame that cannot fit in the internal
     * buffer (typically a corrupted length field). Only profiles with a length field carry such
     * a claim.
     */
    private claimsOversizeFrame(data: Uint8Array): boolean {
        const payload = this.config.payload;
        if (!payload.hasLength || data.length < this.headerSize) return false;
        let off = this.config.header.numStartBytes;
        if (payload.hasSeq) off++;
        if (payload.hasSysId) off++;
        if (payload.hasCompId) off++;
        const payloadLen = payload.lengthBytes === 1 ? data[off] : data[off] | (data[off + 1] << 8);
        return this.headerSize + this.footerSize + payloadLen > this.bufferSize;
    }

    private parseBuffer(buffer: Uint8Array): FrameMsgInfo {
        if (this.config.payload.hasCrc || this.config.payload.hasLength) {
            return parseFrameWithCrc(this.config, buffer, this.getMessageInfo);
        }
        return parseFrameMinimal(this.config, buffer, this.getMessageInfo);
    }

    // =========================================================================
    // Common API
    // =========================================================================

    /** Check if there might be more data to parse (buffer mode only). */
    hasMore(): boolean {
        if (this._state !== AccumulatingReaderState.BUFFER_MODE) return false;
        return (this.internalDataLen > 0) || (this.currentBuffer !== null && this.currentOffset < this.currentSize);
    }

    /** Check if there's a partial message waiting for more data. */
    hasPartial(): boolean {
        return this.internalDataLen > 0;
    }

    /** Get the size of the partial message data (0 if none). */
    partialSize(): number {
        return this.internalDataLen;
    }

    /** Get current parser state (for debugging). */
    get state(): AccumulatingReaderState {
        return this._state;
    }

    /** Reset the reader, clearing any partial message data. */
    reset(): void {
        this.internalDataLen = 0;
        this.bytesAppendedToInternal = 0;
        this.expectedFrameSize = 0;
        this._state = AccumulatingReaderState.IDLE;
        this.currentBuffer = null;
        this.currentSize = 0;
        this.currentOffset = 0;
        this._lastSeq = null;
    }

    /** Get a snapshot of the current diagnostic counters. */
    get diagnostics(): ParserDiagnostics {
        return { ...this._diagnostics };
    }

    /** Reset all diagnostic counters to zero. */
    resetDiagnostics(): void {
        this._diagnostics = emptyDiagnostics();
    }

    private withDiagnostics(result: FrameMsgInfo): FrameMsgInfo {
        result.diagnostics = { ...this._diagnostics };
        return result;
    }

    /**
     * Record per-frame diagnostics for a complete frame consumed in buffer mode,
     * matching the stream-mode (pushByte) counter semantics:
     *  - cntLenErrors when the header length is outside [minSize, size]
     *  - cntSeqGaps on valid frames for profiles that carry a sequence number
     * `frame` is the raw frame bytes (start bytes included).
     */
    private recordFrameDiagnostics(frame: Uint8Array, valid: boolean): void {
        const config = this.config;
        // A system message's length is checked when it is parsed (cntSystemRejected).
        if (config.payload.hasLength && this.getMessageInfo && !isSystemCandidate(config, frame)) {
            let lenOffset = config.header.numStartBytes;
            if (config.payload.hasSeq) lenOffset++;
            if (config.payload.hasSysId) lenOffset++;
            if (config.payload.hasCompId) lenOffset++;

            let payloadLen: number;
            if (config.payload.lengthBytes === 1) {
                payloadLen = frame[lenOffset];
            } else {
                payloadLen = frame[lenOffset] | (frame[lenOffset + 1] << 8);
            }

            const headerSize = this.headerSize;
            let fullMsgId = 0;
            if (config.payload.hasPkgId) {
                fullMsgId = frame[headerSize - 2] << 8;
            }
            fullMsgId |= frame[headerSize - 1];
            const info = this.getMessageInfo(fullMsgId);
            if (info !== undefined) {
                const minSize = info.minSize ?? (info.isVariable ? 0 : info.size);
                if (payloadLen > info.size || payloadLen < minSize) {
                    this._diagnostics.cntLenErrors++;
                }
            }
        }
        if (valid && config.payload.hasSeq) {
            const seq = frame[config.header.numStartBytes];
            if (this._lastSeq !== null) {
                const expectedSeq = (this._lastSeq + 1) & 0xFF;
                if (seq !== expectedSeq) {
                    this._diagnostics.cntSeqGaps++;
                }
            }
            this._lastSeq = seq;
        }
    }
}

