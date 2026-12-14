"use strict";
/**
 * The byte buffer every struct-frame message and frame lives in.
 *
 * Under Node.js this is Node's own `Buffer`. Where there is no global `Buffer` (browsers,
 * Deno without Node compatibility, workers) it is `ByteBuffer`: a `Uint8Array` with the
 * subset of Buffer's methods that struct-frame uses, built on `DataView`, `TextEncoder` and
 * `TextDecoder`. Generated code and the runtime import `Buffer` from here and never touch
 * the global, so the same code runs in both places.
 *
 * The `Buffer` type is Node's `Buffer` when the project has Node's type declarations and
 * `ByteBuffer` otherwise, so the runtime type-checks without `@types/node`.
 */
Object.defineProperty(exports, "__esModule", { value: true });
exports.Buffer = exports.ByteBufferStatics = exports.ByteBuffer = void 0;
const textEncoder = new TextEncoder();
// ignoreBOM keeps a leading U+FEFF in the text, as Node's Buffer#toString does.
const textDecoder = new TextDecoder('utf-8', { ignoreBOM: true });
function checkInt(value, min, max, offset, size, length) {
    if (value > max || value < min) {
        throw new RangeError(`The value of "value" is out of range. It must be >= ${min} and <= ${max}. Received ${value}`);
    }
    if (offset < 0 || offset + size > length) {
        throw new RangeError(`Attempt to access memory outside buffer bounds (offset ${offset}, size ${size})`);
    }
}
function checkBigInt(value, min, max) {
    if (typeof value !== 'bigint') {
        throw new TypeError(`The "value" argument must be of type bigint. Received ${typeof value}`);
    }
    if (value > max || value < min) {
        throw new RangeError(`The value of "value" is out of range. It must be >= ${min} and <= ${max}. Received ${value}`);
    }
}
const U64_MAX = (BigInt(1) << BigInt(64)) - BigInt(1);
const I64_MIN = -(BigInt(1) << BigInt(63));
const I64_MAX = (BigInt(1) << BigInt(63)) - BigInt(1);
/** A `Uint8Array` with the Buffer methods struct-frame uses, for runtimes without Node's `Buffer`. */
class ByteBuffer extends Uint8Array {
    get view() {
        if (this._dv === undefined) {
            this._dv = new DataView(this.buffer, this.byteOffset, this.byteLength);
        }
        return this._dv;
    }
    // --- views and copies ----------------------------------------------------------------------
    /** A view of bytes `start` to `end` (no copy), like Node's `Buffer#slice`. */
    slice(start, end) {
        return this.subarray(start, end);
    }
    subarray(start, end) {
        return super.subarray(start, end);
    }
    /** Copies bytes `sourceStart` to `sourceEnd` into `target` at `targetStart`; returns the count. */
    copy(target, targetStart = 0, sourceStart = 0, sourceEnd = this.length) {
        if (targetStart < 0 || sourceStart < 0) {
            throw new RangeError('The value of "targetStart" and "sourceStart" must be >= 0');
        }
        const end = Math.min(sourceEnd, this.length);
        const count = Math.max(0, Math.min(end - sourceStart, target.length - targetStart));
        if (count > 0) {
            target.set(this.subarray(sourceStart, sourceStart + count), targetStart);
        }
        return count;
    }
    /** True when `other` holds the same bytes. */
    equals(other) {
        if (this.length !== other.length)
            return false;
        for (let i = 0; i < this.length; i++) {
            if (this[i] !== other[i])
                return false;
        }
        return true;
    }
    // --- text ----------------------------------------------------------------------------------
    /** The bytes as text: `'utf8'` (the default) or `'hex'`. */
    toString(encoding = 'utf8', start = 0, end = this.length) {
        const bytes = this.subarray(start, end);
        switch (encoding.toLowerCase()) {
            case 'utf8':
            case 'utf-8':
                return textDecoder.decode(bytes);
            case 'hex': {
                let s = '';
                for (let i = 0; i < bytes.length; i++)
                    s += bytes[i].toString(16).padStart(2, '0');
                return s;
            }
            default:
                throw new TypeError(`Unknown encoding: ${encoding}`);
        }
    }
    /**
     * Writes `text` as UTF-8 at `offset`, at most `length` bytes and never part of a character;
     * returns the bytes written.
     */
    write(text, offset = 0, length = this.length - offset, encoding = 'utf8') {
        const enc = encoding.toLowerCase();
        if (enc !== 'utf8' && enc !== 'utf-8') {
            throw new TypeError(`Unknown encoding: ${encoding}`);
        }
        if (offset < 0 || offset > this.length) {
            throw new RangeError(`The value of "offset" is out of range. Received ${offset}`);
        }
        const room = this.subarray(offset, offset + Math.max(0, Math.min(length, this.length - offset)));
        return textEncoder.encodeInto(text, room).written ?? 0;
    }
    // --- little-endian numbers -----------------------------------------------------------------
    readUInt8(offset = 0) { return this.view.getUint8(offset); }
    readInt8(offset = 0) { return this.view.getInt8(offset); }
    readUInt16LE(offset = 0) { return this.view.getUint16(offset, true); }
    readInt16LE(offset = 0) { return this.view.getInt16(offset, true); }
    readUInt32LE(offset = 0) { return this.view.getUint32(offset, true); }
    readInt32LE(offset = 0) { return this.view.getInt32(offset, true); }
    readFloatLE(offset = 0) { return this.view.getFloat32(offset, true); }
    readDoubleLE(offset = 0) { return this.view.getFloat64(offset, true); }
    readBigUInt64LE(offset = 0) { return this.view.getBigUint64(offset, true); }
    readBigInt64LE(offset = 0) { return this.view.getBigInt64(offset, true); }
    writeUInt8(value, offset = 0) {
        checkInt(value, 0, 0xff, offset, 1, this.length);
        this.view.setUint8(offset, value);
        return offset + 1;
    }
    writeInt8(value, offset = 0) {
        checkInt(value, -0x80, 0x7f, offset, 1, this.length);
        this.view.setInt8(offset, value);
        return offset + 1;
    }
    writeUInt16LE(value, offset = 0) {
        checkInt(value, 0, 0xffff, offset, 2, this.length);
        this.view.setUint16(offset, value, true);
        return offset + 2;
    }
    writeInt16LE(value, offset = 0) {
        checkInt(value, -0x8000, 0x7fff, offset, 2, this.length);
        this.view.setInt16(offset, value, true);
        return offset + 2;
    }
    writeUInt32LE(value, offset = 0) {
        checkInt(value, 0, 0xffffffff, offset, 4, this.length);
        this.view.setUint32(offset, value, true);
        return offset + 4;
    }
    writeInt32LE(value, offset = 0) {
        checkInt(value, -0x80000000, 0x7fffffff, offset, 4, this.length);
        this.view.setInt32(offset, value, true);
        return offset + 4;
    }
    writeFloatLE(value, offset = 0) {
        this.view.setFloat32(offset, value, true);
        return offset + 4;
    }
    writeDoubleLE(value, offset = 0) {
        this.view.setFloat64(offset, value, true);
        return offset + 8;
    }
    writeBigUInt64LE(value, offset = 0) {
        checkBigInt(value, BigInt(0), U64_MAX);
        this.view.setBigUint64(offset, value, true);
        return offset + 8;
    }
    writeBigInt64LE(value, offset = 0) {
        checkBigInt(value, I64_MIN, I64_MAX);
        this.view.setBigInt64(offset, value, true);
        return offset + 8;
    }
}
exports.ByteBuffer = ByteBuffer;
// --- the statics (Buffer.alloc, Buffer.from, ...) ----------------------------------------------
// A plain object rather than statics of ByteBuffer: Uint8Array.from has another signature.
function fromString(text, encoding) {
    switch (encoding.toLowerCase()) {
        case 'utf8':
        case 'utf-8': {
            const bytes = textEncoder.encode(text);
            return new ByteBuffer(bytes.buffer, bytes.byteOffset, bytes.byteLength);
        }
        case 'hex': {
            const n = text.length >>> 1;
            const out = new ByteBuffer(n);
            for (let i = 0; i < n; i++) {
                const pair = text.substring(i * 2, i * 2 + 2);
                if (!/^[0-9a-fA-F]{2}$/.test(pair))
                    return out.subarray(0, i); // stops at the first bad pair, as Node does
                out[i] = parseInt(pair, 16);
            }
            return out;
        }
        default:
            throw new TypeError(`Unknown encoding: ${encoding}`);
    }
}
/** The statics of Node's `Buffer` that struct-frame uses, for `ByteBuffer`. */
exports.ByteBufferStatics = {
    /** A zero-filled buffer of `size` bytes. */
    alloc(size) {
        return new ByteBuffer(size);
    },
    /**
     * A view of an `ArrayBuffer` (no copy), a copy of an array or `Uint8Array`, or the bytes of
     * a string (`'utf8'` or `'hex'`).
     */
    from(value, byteOffsetOrEncoding, length) {
        if (typeof value === 'string') {
            return fromString(value, typeof byteOffsetOrEncoding === 'string' ? byteOffsetOrEncoding : 'utf8');
        }
        if (value instanceof ArrayBuffer ||
            (typeof SharedArrayBuffer !== 'undefined' && value instanceof SharedArrayBuffer)) {
            const offset = typeof byteOffsetOrEncoding === 'number' ? byteOffsetOrEncoding : 0;
            const buffer = value;
            return new ByteBuffer(buffer, offset, length ?? buffer.byteLength - offset);
        }
        const source = ArrayBuffer.isView(value) || Array.isArray(value)
            ? value
            : Array.from(value);
        const out = new ByteBuffer(source.length);
        out.set(source);
        return out;
    },
    /** True for a `ByteBuffer`. */
    isBuffer(value) {
        return value instanceof ByteBuffer;
    },
    /** The buffers one after another, in a new buffer of `totalLength` bytes (their sum by default). */
    concat(list, totalLength) {
        const size = totalLength ?? list.reduce((n, b) => n + b.length, 0);
        const out = new ByteBuffer(size);
        let pos = 0;
        for (const b of list) {
            if (pos >= size)
                break;
            const part = b.length <= size - pos ? b : b.subarray(0, size - pos);
            out.set(part, pos);
            pos += part.length;
        }
        return out;
    },
    /** Bytes in the UTF-8 encoding of `text`. */
    byteLength(text) {
        return textEncoder.encode(text).length;
    },
};
const nodeBuffer = globalThis.Buffer;
/** Node's `Buffer` where there is one, `ByteBuffer` everywhere else. */
exports.Buffer = (typeof nodeBuffer === 'function' ? nodeBuffer : exports.ByteBufferStatics);
