"""LayerLight hardware abstraction (H0 + H1): interfaces, frame translation, verification, authorization, a fake device and the
DeviceManager state machine. OFFLINE ONLY in this stage: nothing here imports `hid`, enumerates devices or sends a packet.

The existing flat protocol/transport/Stage modules are used (never copied or changed); the engine, models, app, devices and GUI do not
import this package. Importing it has no side effects on any device.
"""
from .auth import AuthorizationError, Authorizer, Grant, Permission, read_digest, write_digest
from .eligibility import FIRST_APPLY_POLICY, MappingStatus, PolicyError, WritePolicy, mapping_status
from .fake import (SIM_DEFAULT_MAX_PACKETS, FakeDevice, FakeFinder, FakeKeyboard, Fault, FaultKind, FaultPlan, PacketCapReached,
                   SimTransport, default_rgb)
from .interfaces import (BadAcknowledgement, DeviceFinder, DeviceInfo, DeviceSnapshot, HardwareError, InsufficientPacketBudget,
                         KeyboardDevice, PartialWriteError, Transport, TransportDisconnected, TransportFault, TransportTimeout, WriteOutcome,
                         WriteReceipt)
from .manager import ALLOWED_TRANSITIONS, ApplyPlan, ApplyResult, ConnectionState, DeviceManager
from .translator import FrameTranslator, TranslationError, TranslationResult
from .urx75 import ALLOWED_TRANSPORT_TYPES, PHYSICAL_TRANSPORT_APPROVED, URX75_INFO, TransportNotApproved, Urx75Device
from .workflow import (APPLY_PACKETS, CAP_CHOICES, DEFAULT_CAP, DEVICE_NAME, READ_PACKETS, ActionResult, ApplyView, CountingAuthorizer, DeviceStatus, DeviceWorkflow,
                       DiffRow, ReviewView, RowKind, SimFault, SimUrx75Finder)
from .verify import (VerificationError, VerificationResult, check_only_allowed_changed, diff_leds, diff_offsets, settings_unchanged,
                     verify_readback)
