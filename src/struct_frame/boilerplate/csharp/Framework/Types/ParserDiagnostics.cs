namespace StructFrame
{
    /// <summary>
    /// Diagnostic counters for AccumulatingReader (stream mode).
    ///
    /// All counters accumulate over the reader's lifetime.
    /// Call <see cref="Framing.AccumulatingReader.ResetDiagnostics"/> to clear them.
    /// </summary>
    public struct ParserDiagnostics
    {
        /// <summary>
        /// Number of complete frames received with a bad CRC.
        /// Indicates noise or corruption on the line.
        /// </summary>
        public int CntCrcFailures { get; set; }

        /// <summary>
        /// Number of times the parser discarded bytes and re-searched for a frame start.
        /// Indicates lost bytes or buffer overflows.
        /// </summary>
        public int CntSyncRecoveries { get; set; }

        /// <summary>
        /// Total bytes discarded when failures forced the parser to restart
        /// searching for the frame start.
        /// </summary>
        public int CntFailedBytes { get; set; }

        /// <summary>
        /// Number of frames where the header length field does not match the expected
        /// message-struct size from the message-info callback.
        /// Vital for detecting mismatched definitions on profiles that carry an explicit length.
        /// </summary>
        public int CntLenErrors { get; set; }

        /// <summary>
        /// Number of sequence-number gaps detected.
        /// Only incremented on profiles that carry a sequence field (e.g. ProfileNetwork).
        /// Indicates dropped packets.
        /// </summary>
        public int CntSeqGaps { get; set; }

        /// <summary>Valid system messages (id-0 frames), delivered or hidden.</summary>
        public int CntSystemFrames { get; set; }

        /// <summary>
        /// Id-0 frames dropped because their SYS_MSG_ID is unknown or their length is outside
        /// the message's limits.
        /// </summary>
        public int CntSystemRejected { get; set; }

        /// <summary>
        /// Valid frames the reader produced: application frames and system messages, counted
        /// whether or not system messages are delivered.
        /// </summary>
        public int CntValidFrames { get; set; }
    }
}
