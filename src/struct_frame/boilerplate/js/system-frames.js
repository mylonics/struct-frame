"use strict";
/**
 * System messages: struct-frame's own messages (heartbeat, ping, link tests, RPC).
 *
 * A system message is an ordinary frame of the active profile whose message id is 0 (and
 * whose package id is 0 on profiles that have one). The first payload byte is the system
 * message id (see sf-system.structframe.ts), followed by the message's fixed fields and an
 * optional raw tail:
 *
 *     <profile header, MSG_ID = 0> [SYS_MSG_ID] fixed fields [tail] <profile CRC, if any>
 *
 * The length field, where the profile has one, counts the whole payload (1 + fixed + tail).
 * The CRC is the profile's Fletcher-16 with the *system message's* magic bytes mixed in, and
 * the sequence, system and component ids are the profile's own header fields, so system
 * messages share the sender's sequence space with its application frames.
 *
 * Some system messages carry a raw *tail* after their fixed fields (ping padding, link-test
 * data, RPC payloads). A tail needs a length field: on length-less profiles (Minimal) every
 * system message is sent with an empty tail, and a reader sizes the frame from SYS_MSG_ID
 * (1 + fixed size).
 *
 * The frame readers in frame-profiles.ts use this module to recognise system messages; this
 * module only imports types from frame-profiles, so there is no runtime import cycle.
 */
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
exports.TAIL_MESSAGES = exports.MAX_TAIL = exports.SYSTEM_MSG_ID = void 0;
exports.systemMessageInfo = systemMessageInfo;
exports.systemMessageClass = systemMessageClass;
exports.tailLimit = tailLimit;
exports.encodeSystemMessage = encodeSystemMessage;
exports.decodeSystemMessage = decodeSystemMessage;
const payload_types_1 = require("./payload-types");
const frame_base_1 = require("./frame-base");
const sf = __importStar(require("./sf-system.structframe"));
/** Application message id that carries system messages. Schemas cannot declare it. */
exports.SYSTEM_MSG_ID = 0;
/** Largest tail accepted after a system message's fixed fields. */
exports.MAX_TAIL = sf.MAX_TAIL;
const CLASSES = [
    sf.Heartbeat, sf.LinkStats, sf.Ping, sf.Pong, sf.LinkTestStart, sf.LinkTestAck,
    sf.LinkTestData, sf.LinkTestStop, sf.LinkTestReport, sf.RpcRequest, sf.RpcResponse,
];
/** System message ids that may carry a tail. */
exports.TAIL_MESSAGES = new Set([
    sf.Ping._msgid, sf.Pong._msgid, sf.LinkTestData._msgid, sf.RpcRequest._msgid, sf.RpcResponse._msgid,
]);
const MESSAGES = new Map(CLASSES.map((cls) => [cls._msgid, cls]));
const INFOS = new Map(CLASSES.map((cls) => {
    const largest = cls._size + (exports.TAIL_MESSAGES.has(cls._msgid) ? exports.MAX_TAIL : 0);
    // baseSize === size so the CRC is never extension-split.
    const info = {
        size: largest, minSize: cls._size, isVariable: largest !== cls._size,
        magic1: cls._magic1, magic2: cls._magic2, baseSize: largest,
    };
    return [cls._msgid, info];
}));
/**
 * Size limits and magic bytes of a system message (sizes exclude the SYS_MSG_ID byte).
 * `minSize` is the fixed size; `size` also allows MAX_TAIL for the messages that take a tail.
 */
function systemMessageInfo(sysMsgId) {
    return INFOS.get(sysMsgId);
}
/** The generated class of a system message id, or undefined. */
function systemMessageClass(sysMsgId) {
    return MESSAGES.get(sysMsgId);
}
/**
 * Largest tail `config` can carry after system message `sysMsgId` (0 when the message takes
 * no tail or the profile has no length field).
 */
function tailLimit(config, sysMsgId) {
    const cls = MESSAGES.get(sysMsgId);
    if (cls === undefined || !exports.TAIL_MESSAGES.has(sysMsgId) || !config.payload.hasLength)
        return 0;
    return Math.max(0, Math.min(exports.MAX_TAIL, (0, payload_types_1.payloadMaxPayload)(config.payload) - 1 - cls._size));
}
/**
 * Encode a system message (and its tail) as an id-0 frame of `config`.
 *
 * Throws, never truncates, for an unknown message, a tail on a message that takes none or on
 * a profile without a length field, and a tail over the profile's limit (see tailLimit).
 */
function encodeSystemMessage(config, message, options = {}) {
    const cls = message.constructor;
    if (MESSAGES.get(cls._msgid) !== cls) {
        throw new Error(`${cls.name} is not a system message`);
    }
    const sysMsgId = cls._msgid;
    const payloadCfg = config.payload;
    const tail = options.tail ?? new Uint8Array(0);
    if (tail.length > 0) {
        if (!exports.TAIL_MESSAGES.has(sysMsgId)) {
            throw new Error(`${cls.name} does not take a tail`);
        }
        if (!payloadCfg.hasLength) {
            throw new Error(`profile ${config.name} has no length field, so it cannot carry a tail`);
        }
        const limit = tailLimit(config, sysMsgId);
        if (tail.length > limit) {
            throw new RangeError(`tail of ${tail.length} bytes exceeds the limit of ${limit} for ` +
                `${cls.name} on ${config.name}`);
        }
    }
    const fixed = message.serialize?.() ?? message._buffer;
    // Payload: [SYS_MSG_ID] fixed fields [tail]; framed as message id 0 (package 0).
    const payloadLen = 1 + fixed.length + tail.length;
    const starts = config.header.numStartBytes;
    const headerSize = starts + (0, payload_types_1.payloadHeaderSize)(payloadCfg);
    const out = new Uint8Array(headerSize + payloadLen + payloadCfg.crcBytes);
    let idx = 0;
    if (starts >= 1)
        out[idx++] = config.startByte1;
    if (starts >= 2)
        out[idx++] = config.startByte2;
    const crcStart = idx;
    if (payloadCfg.hasSeq)
        out[idx++] = (options.seq ?? 0) & 0xFF;
    if (payloadCfg.hasSysId)
        out[idx++] = (options.sysId ?? 0) & 0xFF;
    if (payloadCfg.hasCompId)
        out[idx++] = (options.compId ?? 0) & 0xFF;
    if (payloadCfg.hasLength) {
        out[idx++] = payloadLen & 0xFF;
        if (payloadCfg.lengthBytes === 2)
            out[idx++] = (payloadLen >> 8) & 0xFF;
    }
    if (payloadCfg.hasPkgId)
        out[idx++] = 0;
    out[idx++] = exports.SYSTEM_MSG_ID;
    out[idx++] = sysMsgId;
    out.set(fixed, idx);
    idx += fixed.length;
    out.set(tail, idx);
    idx += tail.length;
    if (payloadCfg.hasCrc) {
        // Never extension-split: the base size is the whole payload.
        const ck = (0, frame_base_1.fletcherChecksum)(out, crcStart, idx, cls._magic1, cls._magic2);
        out[idx++] = ck[0];
        out[idx++] = ck[1];
    }
    return out;
}
/** The message and tail of a valid system message returned by a reader (`frame.isSystem`). */
function decodeSystemMessage(frame) {
    const cls = MESSAGES.get(frame.msgId);
    if (cls === undefined) {
        throw new Error(`unknown system message id 0x${frame.msgId.toString(16).padStart(2, '0').toUpperCase()}`);
    }
    const data = frame.msgData.subarray(0, frame.msgLen);
    return {
        message: cls.deserialize(data.slice(0, cls._size), 'fixed'),
        tail: data.slice(cls._size),
    };
}
