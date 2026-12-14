"use strict";
/**
 * Base class and utilities for struct-frame generated message classes.
 *
 * This module provides a lightweight base class that generated message classes
 * extend. The generated code handles field access directly for better performance
 * and type safety.
 */
Object.defineProperty(exports, "__esModule", { value: true });
exports.MessageBase = void 0;
const bytes_1 = require("./bytes");
/**
 * Base class for all generated message types.
 * Provides common buffer management and utility methods.
 *
 * Generated classes extend this and add typed field accessors
 * that read/write directly to the buffer at compile-time known offsets.
 */
class MessageBase {
    /**
     * Create a new message instance.
     * @param bufferOrInit Optional buffer to wrap, or an init object with field values.
     *                     If not provided, allocates a new zero-filled buffer.
     */
    constructor(bufferOrInit) {
        const size = this.constructor._size;
        if (bytes_1.Buffer.isBuffer(bufferOrInit)) {
            // Wrap the Buffer directly without copying
            this._buffer = bufferOrInit;
        }
        else if (bufferOrInit instanceof Uint8Array) {
            // Wrap the Uint8Array directly without copying — used for read-only parsing
            // on the hot receive path to avoid a redundant allocation + memcpy.
            this._buffer = bytes_1.Buffer.from(bufferOrInit.buffer, bufferOrInit.byteOffset, bufferOrInit.byteLength);
        }
        else {
            const defaultBytes = this.constructor._defaultBytes;
            this._buffer = defaultBytes ? bytes_1.Buffer.from(defaultBytes) : bytes_1.Buffer.alloc(size);
            // If init object provided, apply values after subclass constructor runs
            // This is handled by generated constructors calling _applyInit()
        }
    }
    /**
     * Apply initialization values from an object.
     * Called by generated constructors after super() when init object is provided.
     */
    _applyInit(init) {
        for (const [key, value] of Object.entries(init)) {
            if (value !== undefined && key in this) {
                this[key] = value;
            }
        }
    }
    /**
     * A new message with every field at its schema default.
     */
    static defaults() {
        return new this();
    }
    /**
     * Set every field back to its schema default.
     * @returns this message, for chaining
     */
    reset() {
        const defaults = this.constructor._defaultBytes;
        if (defaults) {
            bytes_1.Buffer.from(defaults.buffer, defaults.byteOffset, defaults.byteLength).copy(this._buffer);
        }
        else {
            this._buffer.fill(0);
        }
        return this;
    }
    /**
     * True when the message (or, with a field name, that one field) encodes exactly
     * like a message at its schema defaults.
     * @param field Optional schema field name (camelCase, e.g. "retryMs")
     */
    isDefault(field) {
        const ctor = this.constructor;
        const encode = (m) => bytes_1.Buffer.from(m.serialize());
        const fresh = encode(new ctor());
        if (field === undefined) {
            return encode(this).equals(fresh);
        }
        const props = this.constructor
            ._fieldProps?.[field];
        if (!props) {
            throw new Error(`${ctor.name} has no field '${field}'`);
        }
        const probe = new ctor();
        for (const prop of props) {
            probe[prop] = this[prop];
        }
        return encode(probe).equals(fresh);
    }
    /**
     * Get the size of this message in bytes.
     */
    getSize() {
        return this.constructor._size;
    }
    /**
     * Get the message ID for this message type.
     * Returns undefined if no message ID is defined.
     */
    getMsgId() {
        return this.constructor._msgid;
    }
    /**
     * Get the magic1 checksum value for this message type.
     * Returns 0 if not defined.
     */
    getMagic1() {
        return this.constructor._magic1 ?? 0;
    }
    /**
     * Get the magic2 checksum value for this message type.
     * Returns 0 if not defined.
     */
    getMagic2() {
        return this.constructor._magic2 ?? 0;
    }
    /**
     * Get the base (non-extension) size for this message type.
     * Returns the full size if no extensions are defined.
     */
    getBaseSize() {
        return this.constructor._baseSize ?? this.getSize();
    }
    /**
     * Get the raw buffer containing the message data.
     */
    static raw(instance) {
        return instance._buffer;
    }
    // =========================================================================
    // Helper methods for reading fields from the buffer.
    // These are called by generated getter methods.
    // =========================================================================
    _readInt8(offset) {
        return this._buffer.readInt8(offset);
    }
    _readUInt8(offset) {
        return this._buffer.readUInt8(offset);
    }
    _readInt16LE(offset) {
        return this._buffer.readInt16LE(offset);
    }
    _readUInt16LE(offset) {
        return this._buffer.readUInt16LE(offset);
    }
    _readInt32LE(offset) {
        return this._buffer.readInt32LE(offset);
    }
    _readUInt32LE(offset) {
        return this._buffer.readUInt32LE(offset);
    }
    _readBigInt64LE(offset) {
        return this._buffer.readBigInt64LE(offset);
    }
    _readBigUInt64LE(offset) {
        return this._buffer.readBigUInt64LE(offset);
    }
    _readFloat32LE(offset) {
        return this._buffer.readFloatLE(offset);
    }
    _readFloat64LE(offset) {
        return this._buffer.readDoubleLE(offset);
    }
    _readBoolean8(offset) {
        return this._buffer.readUInt8(offset) !== 0;
    }
    _readString(offset, size) {
        const strBytes = this._buffer.subarray(offset, offset + size);
        const nullIndex = strBytes.indexOf(0);
        if (nullIndex >= 0) {
            return strBytes.subarray(0, nullIndex).toString('utf8');
        }
        return strBytes.toString('utf8');
    }
    _readInt8Array(offset, length) {
        const result = new Int8Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readInt8(offset + i);
        return result;
    }
    _readUInt8Array(offset, length) {
        // Uint8Array.from makes a copy so the returned array is independent of the
        // internal buffer (callers may store or mutate the result freely).
        return Uint8Array.from(this._buffer.subarray(offset, offset + length));
    }
    _readInt16Array(offset, length) {
        const result = new Int16Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readInt16LE(offset + i * 2);
        return result;
    }
    _readUInt16Array(offset, length) {
        const result = new Uint16Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readUInt16LE(offset + i * 2);
        return result;
    }
    _readInt32Array(offset, length) {
        const result = new Int32Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readInt32LE(offset + i * 4);
        return result;
    }
    _readUInt32Array(offset, length) {
        const result = new Uint32Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readUInt32LE(offset + i * 4);
        return result;
    }
    _readBigInt64Array(offset, length) {
        const result = new BigInt64Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readBigInt64LE(offset + i * 8);
        return result;
    }
    _readBigUInt64Array(offset, length) {
        const result = new BigUint64Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readBigUInt64LE(offset + i * 8);
        return result;
    }
    _readFloat32Array(offset, length) {
        const result = new Float32Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readFloatLE(offset + i * 4);
        return result;
    }
    _readFloat64Array(offset, length) {
        const result = new Float64Array(length);
        for (let i = 0; i < length; i++)
            result[i] = this._buffer.readDoubleLE(offset + i * 8);
        return result;
    }
    _readStructArray(offset, length, ctor) {
        const result = [];
        const elemSize = ctor._size;
        for (let i = 0; i < length; i++) {
            const elemOffset = offset + i * elemSize;
            const elemBuffer = this._buffer.subarray(elemOffset, elemOffset + elemSize);
            result.push(new ctor(elemBuffer));
        }
        return result;
    }
    // =========================================================================
    // Helper methods for writing fields to the buffer.
    // These are called by generated setter methods.
    // =========================================================================
    _writeInt8(offset, value) {
        this._buffer.writeInt8(value, offset);
    }
    _writeUInt8(offset, value) {
        this._buffer.writeUInt8(value, offset);
    }
    _writeInt16LE(offset, value) {
        this._buffer.writeInt16LE(value, offset);
    }
    _writeUInt16LE(offset, value) {
        this._buffer.writeUInt16LE(value, offset);
    }
    _writeInt32LE(offset, value) {
        this._buffer.writeInt32LE(value, offset);
    }
    _writeUInt32LE(offset, value) {
        this._buffer.writeUInt32LE(value, offset);
    }
    _writeBigInt64LE(offset, value) {
        this._buffer.writeBigInt64LE(BigInt(value), offset);
    }
    _writeBigUInt64LE(offset, value) {
        this._buffer.writeBigUInt64LE(BigInt(value), offset);
    }
    _writeFloat32LE(offset, value) {
        this._buffer.writeFloatLE(value, offset);
    }
    _writeFloat64LE(offset, value) {
        this._buffer.writeDoubleLE(value, offset);
    }
    _writeBoolean8(offset, value) {
        this._buffer.writeUInt8(value ? 1 : 0, offset);
    }
    _writeString(offset, size, value) {
        this._buffer.fill(0, offset, offset + size);
        // Write directly into the destination buffer (capped at `size`) rather than
        // allocating a temporary Buffer and copying — saves one allocation + one copy
        // per string field on the encode path. Truncation is byte-level, identical to
        // the previous Buffer.from(...).copy(...) behavior.
        // Returns the actual UTF-8 byte count written (Buffer.write() stops at a
        // codepoint boundary rather than splitting a multi-byte sequence), so
        // callers can use it as the authoritative length for a paired
        // length-prefix field instead of the source string's .length (UTF-16
        // code units, which undercounts any multibyte character).
        return this._buffer.write(String(value || ''), offset, size, 'utf8');
    }
    _writeInt8Array(offset, length, value) {
        const copyLen = Math.min(value.length, length);
        for (let i = 0; i < copyLen; i++)
            this._buffer.writeInt8(value[i], offset + i);
        this._buffer.fill(0, offset + copyLen, offset + length);
    }
    _writeUInt8Array(offset, length, value) {
        const copyLen = Math.min(value.length, length);
        for (let i = 0; i < copyLen; i++)
            this._buffer[offset + i] = value[i];
        this._buffer.fill(0, offset + copyLen, offset + length);
    }
    _writeInt16Array(offset, length, value) {
        for (let i = 0; i < length; i++) {
            this._buffer.writeInt16LE(i < value.length ? value[i] : 0, offset + i * 2);
        }
    }
    _writeUInt16Array(offset, length, value) {
        for (let i = 0; i < length; i++) {
            this._buffer.writeUInt16LE(i < value.length ? value[i] : 0, offset + i * 2);
        }
    }
    _writeInt32Array(offset, length, value) {
        for (let i = 0; i < length; i++) {
            this._buffer.writeInt32LE(i < value.length ? value[i] : 0, offset + i * 4);
        }
    }
    _writeUInt32Array(offset, length, value) {
        for (let i = 0; i < length; i++) {
            this._buffer.writeUInt32LE(i < value.length ? value[i] : 0, offset + i * 4);
        }
    }
    _writeBigInt64Array(offset, length, value) {
        for (let i = 0; i < length; i++) {
            this._buffer.writeBigInt64LE(i < value.length ? BigInt(value[i]) : 0n, offset + i * 8);
        }
    }
    _writeBigUInt64Array(offset, length, value) {
        for (let i = 0; i < length; i++) {
            this._buffer.writeBigUInt64LE(i < value.length ? BigInt(value[i]) : 0n, offset + i * 8);
        }
    }
    _writeFloat32Array(offset, length, value) {
        for (let i = 0; i < length; i++) {
            this._buffer.writeFloatLE(i < value.length ? value[i] : 0, offset + i * 4);
        }
    }
    _writeFloat64Array(offset, length, value) {
        for (let i = 0; i < length; i++) {
            this._buffer.writeDoubleLE(i < value.length ? value[i] : 0, offset + i * 8);
        }
    }
    _writeStructArray(offset, length, elemSize, value, ctor) {
        const arr = value || [];
        for (let i = 0; i < length; i++) {
            const elemOffset = offset + i * elemSize;
            if (i < arr.length && arr[i]) {
                const element = arr[i];
                let srcBuffer;
                if (element instanceof MessageBase) {
                    srcBuffer = element._buffer;
                }
                else if (typeof element === 'object' && element !== null) {
                    const tempStruct = new ctor();
                    const elemObj = element;
                    const tempStructObj = tempStruct;
                    for (const key of Object.keys(elemObj)) {
                        tempStructObj[key] = elemObj[key];
                    }
                    srcBuffer = tempStruct._buffer;
                }
                else {
                    this._buffer.fill(0, elemOffset, elemOffset + elemSize);
                    continue;
                }
                srcBuffer.copy(this._buffer, elemOffset, 0, elemSize);
            }
            else {
                this._buffer.fill(0, elemOffset, elemOffset + elemSize);
            }
        }
    }
}
exports.MessageBase = MessageBase;
