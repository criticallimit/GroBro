from typing import Optional
from datetime import datetime
import struct
import logging
from pydantic.main import BaseModel
from enum import Enum
from grobro.model.growatt_registers import GrowattRegisterPosition

LOG = logging.getLogger(__name__)

_HEADER = struct.Struct(">HHHBB30s")
_BLOCK_HEADER = struct.Struct(">HH")
_METADATA = struct.Struct(">30s7B")
_WRITE_SINGLE_ACK = struct.Struct(">HBH")
HEADER_SIZE = _HEADER.size
METADATA_SIZE = _METADATA.size
WRITE_SINGLE_ACK_SIZE = _WRITE_SINGLE_ACK.size
MIN_BLOCK_SIZE = 6  # start + end + one 16-bit register
TRAILER_SIZE = 2  # Growatt packets commonly carry a two-byte protocol trailer/CRC


def encode_modbus_device_id(device_id: str) -> bytes:
    """Encode the fixed serial field without silently changing its identity."""
    encoded = device_id.encode("ascii")
    if len(encoded) > 30:
        raise ValueError("Growatt Modbus device id exceeds 30 ASCII bytes")
    return encoded.ljust(30, b"\x00")


class GrowattModbusBlock(BaseModel):
    """
    Represents a block of modbus registers.
    start, end are the number of the first and last register included.
    values are the registers between start and end, each value 2 bytes.

    Each register block:
        - H - 2 byte start register
        - H - 2 byte end register (M=end-start+1)
        - M x H - M x 2 byte register values
    """

    start: int
    end: int
    values: bytes

    @staticmethod
    def parse_grobro(buffer, offset: int = 0) -> Optional["GrowattModbusBlock"]:
        try:
            buffer_len = len(buffer)
            if offset < 0 or buffer_len - offset < _BLOCK_HEADER.size:
                return None

            start, end = _BLOCK_HEADER.unpack_from(buffer, offset)
            if end < start:
                message_type = struct.unpack_from(">H", buffer, 6)[0] if buffer_len >= 8 else None
                modbus_function = buffer[7] if buffer_len >= 8 else None
                LOG.warning(
                    "Invalid register block range %s..%s "
                    "(message_type=%s function=%s packet_bytes=%s block_offset=%s)",
                    start, end,
                    f"0x{message_type:04X}" if message_type is not None else "unknown",
                    modbus_function if modbus_function is not None else "unknown",
                    buffer_len, offset,
                )
                return None

            register_count = end - start + 1
            expected_size = _BLOCK_HEADER.size + register_count * 2
            available = buffer_len - offset
            if available < expected_size:
                message_type = struct.unpack_from(">H", buffer, 6)[0] if buffer_len >= 8 else None
                modbus_function = buffer[7] if buffer_len >= 8 else None
                LOG.warning(
                    "Truncated register block %s..%s: need %s bytes, got %s "
                    "(message_type=%s function=%s packet_bytes=%s block_offset=%s)",
                    start,
                    end,
                    expected_size,
                    available,
                    f"0x{message_type:04X}" if message_type is not None else "unknown",
                    modbus_function if modbus_function is not None else "unknown",
                    buffer_len,
                    offset,
                )
                return None

            values_start = offset + _BLOCK_HEADER.size
            values_end = offset + expected_size
            return GrowattModbusBlock(
                start=start,
                end=end,
                values=buffer[values_start:values_end],
            )
        except (struct.error, ValueError) as exc:
            LOG.warning("Parsing GrowattModbusBlock: %s", exc)
            return None

    def build_grobro(self) -> bytes:
        return _BLOCK_HEADER.pack(self.start, self.end) + self.values

    def size(self):
        return _BLOCK_HEADER.size + len(self.values)


class GrowattModbusFunction(int, Enum):
    READ_HOLDING_REGISTER = 3
    READ_INPUT_REGISTER = 4
    READ_SINGLE_REGISTER = 5
    PRESET_SINGLE_REGISTER = 6
    PRESET_MULTIPLE_REGISTER = 16
    VENDOR_100 = 100


MODBUS_FUNCTION_VALUES = frozenset(entry.value for entry in GrowattModbusFunction)


class GrowattMetadata(BaseModel):
    """
    Represents metadata within a READ_INPUT_REGISTER message.

    Structure:
    - 30s - zero padded device serial
    - 7B - timestamp in interesting format
    """

    device_sn: str
    timestamp: Optional[datetime]

    def size(self):
        return METADATA_SIZE

    @staticmethod
    def parse_grobro(buffer, offset: int = 0) -> Optional["GrowattMetadata"]:
        if offset < 0 or len(buffer) - offset < METADATA_SIZE:
            return None

        try:
            (
                device_serial_raw,
                year,
                month,
                day,
                hour,
                minute,
                second,
                millis,
            ) = _METADATA.unpack_from(buffer, offset)
            device_serial = device_serial_raw.decode("ascii", errors="ignore").strip("\x00")
        except struct.error:
            return None

        timestamp = None
        try:
            timestamp = datetime(
                year + 2000,
                month,
                day,
                hour,
                minute,
                second,
                microsecond=millis * 1000,
            )
        except ValueError:
            pass

        return GrowattMetadata(device_sn=device_serial, timestamp=timestamp)

    def build_grobro(self) -> bytes:
        if self.timestamp is None:
            raise ValueError("metadata timestamp is required when building a message")

        return _METADATA.pack(
            encode_modbus_device_id(self.device_sn),
            self.timestamp.year - 2000,
            self.timestamp.month,
            self.timestamp.day,
            self.timestamp.hour,
            self.timestamp.minute,
            self.timestamp.second,
            int(self.timestamp.microsecond / 1000),
        )


class GrowattModbusWriteAck(BaseModel):
    """Acknowledgement returned by Growatt for Modbus function 6 writes.

    Device replies use a compact non-block layout:
    register (uint16), status (uint8), echoed value (uint16), optional trailer.
    """

    register_no: int
    value: int
    status: int

    @staticmethod
    def parse_grobro(buffer: bytes, offset: int = 0) -> Optional["GrowattModbusWriteAck"]:
        if offset < 0 or len(buffer) - offset < WRITE_SINGLE_ACK_SIZE:
            return None
        try:
            register_no, status, value = _WRITE_SINGLE_ACK.unpack_from(buffer, offset)
        except struct.error:
            return None
        return GrowattModbusWriteAck(
            register_no=register_no,
            value=value,
            status=status,
        )

    def build_grobro(self) -> bytes:
        return _WRITE_SINGLE_ACK.pack(self.register_no, self.status, self.value)

    def size(self) -> int:
        return WRITE_SINGLE_ACK_SIZE


class GrowattModbusMessage(BaseModel):
    """
    Represents a block of modbus registers sent by the growatt device.

    Header Structure:
        - H - 2 byte unknown
        - H - 2 byte constant 7
        - H - 2 byte message length (excluding register count, constant and message length)
        - B - 1 byte modbus device address (seems to be constant 1 in mqtt)
        - B - 1 byte function
        - 30s - 30 byte zero-padded device id
        - optional GrowattModbusMetadata - present for input registers and metadata-bearing holding-register dumps
        - N register blocks
        - optional 2-byte Growatt trailer/CRC
    """

    unknown: int
    device_id: str
    metadata: Optional[GrowattMetadata] = None
    function: GrowattModbusFunction
    register_blocks: list[GrowattModbusBlock]
    write_ack: Optional[GrowattModbusWriteAck] = None

    @property
    def msg_len(self):
        result = 32  # 2 byte msg_type + 30 byte device id
        if self.metadata:
            result += self.metadata.size()
        for block in self.register_blocks:
            result += block.size()
        if self.write_ack:
            result += self.write_ack.size()
        return result

    def get_data(self, pos: GrowattRegisterPosition):
        blocks = self.register_blocks

        if len(blocks) == 1:
            block = blocks[0]
            if block.start > pos.register_no or block.end < pos.register_no:
                return None
            block_pos = (pos.register_no - block.start) * 2 + pos.offset
            end_pos = block_pos + pos.size
            if block_pos < 0 or end_pos > len(block.values):
                return None
            return block.values[block_pos:end_pos]

        for block in blocks:
            if block.start > pos.register_no or block.end < pos.register_no:
                continue
            block_pos = (pos.register_no - block.start) * 2 + pos.offset
            end_pos = block_pos + pos.size
            if block_pos < 0 or end_pos > len(block.values):
                return None
            return block.values[block_pos:end_pos]
        return None

    @staticmethod
    def parse_grobro(buffer) -> Optional["GrowattModbusMessage"]:
        try:
            buffer_len = len(buffer)
            if buffer_len < HEADER_SIZE:
                return None

            unknown, constant_7, msg_len, _constant_1, function, device_id_raw = _HEADER.unpack_from(
                buffer, 0
            )

            if constant_7 != 7:
                LOG.debug("Unexpected Growatt header constant: %s", constant_7)
                return None
            if msg_len != buffer_len - 8:
                return None

            device_id = device_id_raw.decode("ascii", errors="ignore").strip("\x00")
            if function not in MODBUS_FUNCTION_VALUES:
                LOG.debug("Unknown modbus function for %s: %s", device_id, function)
                return None

            register_blocks = []
            offset = HEADER_SIZE

            metadata = None
            if function == GrowattModbusFunction.READ_INPUT_REGISTER or (
                function == GrowattModbusFunction.READ_HOLDING_REGISTER
                and buffer_len - offset >= METADATA_SIZE + MIN_BLOCK_SIZE
                and buffer[offset:offset + 30].rstrip(b"\x00") == device_id_raw.rstrip(b"\x00")
            ):
                metadata = GrowattMetadata.parse_grobro(buffer, offset)
                if metadata is None:
                    LOG.warning("Missing or truncated input-register metadata for %s", device_id)
                    return None
                offset += METADATA_SIZE

            # Growatt function 6 acknowledgements are not register blocks. Real
            # NOAH packets use register + echoed value + one-byte status, followed
            # by the normal optional two-byte protocol trailer/CRC.
            if function == GrowattModbusFunction.PRESET_SINGLE_REGISTER:
                remaining = buffer_len - offset
                if remaining not in (
                    WRITE_SINGLE_ACK_SIZE,
                    WRITE_SINGLE_ACK_SIZE + TRAILER_SIZE,
                ):
                    LOG.debug(
                        "Unexpected single-register write ACK size for %s: %s",
                        device_id,
                        remaining,
                    )
                    return None
                write_ack = GrowattModbusWriteAck.parse_grobro(buffer, offset)
                if write_ack is None:
                    return None
                return GrowattModbusMessage(
                    unknown=unknown,
                    metadata=metadata,
                    device_id=device_id,
                    function=function,
                    register_blocks=[],
                    write_ack=write_ack,
                )

            # A one-register block is exactly six bytes. Equality must be accepted
            # so a final single-register block is not skipped.
            while buffer_len - offset >= MIN_BLOCK_SIZE:
                block = GrowattModbusBlock.parse_grobro(buffer, offset)
                if block is None:
                    return None
                register_blocks.append(block)
                offset += block.size()

            remaining = buffer_len - offset
            # Real Growatt telemetry fixtures carry a two-byte trailer/CRC after
            # the last register block. Synthetic/unit-built messages may omit it.
            if remaining not in (0, TRAILER_SIZE):
                LOG.debug(
                    "Unexpected trailing bytes after Modbus blocks for %s: %s",
                    device_id,
                    remaining,
                )
                return None

            return GrowattModbusMessage(
                unknown=unknown,
                metadata=metadata,
                device_id=device_id,
                function=function,
                register_blocks=register_blocks,
            )
        except (struct.error, ValueError) as exc:
            LOG.warning("parsing GrowattModbusMessage: %s", exc)
            return None

    def build_grobro(self) -> bytes:
        result = _HEADER.pack(
            self.unknown,
            7,
            self.msg_len,
            1,
            self.function,
            encode_modbus_device_id(self.device_id),
        )
        if self.metadata:
            result += self.metadata.build_grobro()
        for block in self.register_blocks:
            result += block.build_grobro()
        if self.write_ack:
            result += self.write_ack.build_grobro()
        return result
