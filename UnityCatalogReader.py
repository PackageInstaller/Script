import argparse
import base64
import json
import os
import struct
import sys
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import Any, Dict, List, Optional, Set, Tuple, Union


BINARY_MAGIC_LE = 0x0DE38942
BINARY_MAGIC_BE = 0x4289E30D
NULL_OFFSET = 0xFFFFFFFF
ALT_NULL_OFFSET = 0xFFFFFFFE
UNICODE_STRING_FLAG = 0x80000000
DYNAMIC_STRING_FLAG = 0x40000000
OFFSET_MASK = 0x3FFFFFFF

INT_TYPENAME = "System.Int32"
LONG_TYPENAME = "System.Int64"
BOOL_TYPENAME = "System.Boolean"
STRING_TYPENAME = "System.String"
HASH128_TYPENAME = "UnityEngine.Hash128"
ABRO_TYPENAME = (
    "UnityEngine.ResourceManagement.ResourceProviders.AssetBundleRequestOptions"
)
PLRO_TYPENAME = (
    "UnityEngine.ResourceManagement.ResourceProviders.ProviderLoadRequestOptions"
)

_INT_MATCH_NAMES = frozenset(
    {
        INT_TYPENAME,
        f"mscorlib; {INT_TYPENAME}",
        f"System.Private.CoreLib; {INT_TYPENAME}",
    }
)
_LONG_MATCH_NAMES = frozenset(
    {
        LONG_TYPENAME,
        f"mscorlib; {LONG_TYPENAME}",
        f"System.Private.CoreLib; {LONG_TYPENAME}",
    }
)
_BOOL_MATCH_NAMES = frozenset(
    {
        BOOL_TYPENAME,
        f"mscorlib; {BOOL_TYPENAME}",
        f"System.Private.CoreLib; {BOOL_TYPENAME}",
    }
)
_STRING_MATCH_NAMES = frozenset(
    {
        STRING_TYPENAME,
        f"mscorlib; {STRING_TYPENAME}",
        f"System.Private.CoreLib; {STRING_TYPENAME}",
    }
)
_HASH128_MATCH_NAMES = frozenset({f"UnityEngine.CoreModule; {HASH128_TYPENAME}"})
_ABRO_MATCH_NAMES = frozenset({f"Unity.ResourceManager; {ABRO_TYPENAME}"})
_PLRO_MATCH_NAMES = frozenset({f"Unity.ResourceManager; {PLRO_TYPENAME}"})

_STRUCT_I16 = struct.Struct("<h")
_STRUCT_U16 = struct.Struct("<H")
_STRUCT_U32 = struct.Struct("<I")
_STRUCT_I32 = struct.Struct("<i")
_STRUCT_I64 = struct.Struct("<q")
_STRUCT_U32x2 = struct.Struct("<2I")
_STRUCT_U32x3 = struct.Struct("<3I")
_STRUCT_U32x5 = struct.Struct("<5I")
_STRUCT_I32x2 = struct.Struct("<2i")
_STRUCT_I32x7 = struct.Struct("<7i")
_STRUCT_COMMON_INFO = struct.Struct("<hBBi")
_STRUCT_LOC_BIN = struct.Struct("<4Ii2I")
_STRUCT_STR_REMAP = struct.Struct("<IH")
_STRUCT_PLRO = struct.Struct("<B3xiI")


class CatalogFileType(IntEnum):
    """Catalog文件类型枚举"""

    NONE = 0
    JSON = 1
    BINARY = 2


class ObjectType(IntEnum):
    """序列化对象类型枚举（JSON格式 V1 编码）"""

    AsciiString = 0
    UnicodeString = 1
    UInt16 = 2
    UInt32 = 3
    Int32 = 4
    Hash128 = 5
    Type = 6
    JsonObject = 7


class AssetLoadMode(IntEnum):
    """AssetBundle加载模式"""

    RequestedAssetAndDependencies = 0
    AllPackedAssetsAndDependencies = 1


class CacheProbeMode(IntEnum):
    """AssetBundle缓存探测模式（Unity Addressables v3+）"""

    CachedVersions = 0
    IsVersionCached = 1


@dataclass(frozen=True, slots=True)
class Hash128:
    """Unity Hash128 封装（可哈希，可直接作为资源键）"""

    value: str = ""

    def __str__(self) -> str:
        return self.value

    def to_dict(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class TypeReference:
    """JSON Catalog 中的 Type 引用（可哈希，可直接作为资源键）"""

    clsid: str = ""

    def __str__(self) -> str:
        return self.clsid

    def to_dict(self) -> Dict[str, str]:
        return {"clsid": self.clsid}


@dataclass(slots=True)
class SerializedType:
    """序列化类型"""

    assembly_name: Optional[str] = None
    class_name: str = ""

    def to_dict(self) -> Dict[str, Optional[str]]:
        return {"assembly_name": self.assembly_name, "class_name": self.class_name}

    def get_assembly_short_name(self, version: int = 1) -> Optional[str]:
        """获取程序集短名称（v1/v2 去除逗号后的版本信息，v3 直接使用简名或 None）"""
        if self.assembly_name is None:
            return None
        if version <= 2:
            if "," not in self.assembly_name:
                return self.assembly_name
            return self.assembly_name.split(",", 1)[0]
        return self.assembly_name

    def get_match_name(self, version: int = 1) -> str:
        """获取匹配名称（兼容 bin v1/v2 完整程序集名及 bin v3 标准化类型名）"""
        if not self.assembly_name:
            return self.class_name
        short_name = self.get_assembly_short_name(version)
        if not short_name:
            return self.class_name
        return f"{short_name}; {self.class_name}"


@dataclass(slots=True)
class ObjectInitializationData:
    """对象初始化数据"""

    id: str = ""
    object_type: Optional[SerializedType] = None
    data: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "data": self.data,
            "object_type": self.object_type.to_dict() if self.object_type else None,
        }


@dataclass(slots=True)
class ClassJsonObject:
    """JSON 格式中未做专门结构化解析的 JsonObject 兜底对象"""

    object_type: SerializedType
    json_text: str = ""

    def parse_json(self) -> Optional[Any]:
        """尝试解析 json_text 为 Python 对象"""
        if not self.json_text:
            return None
        try:
            return json.loads(self.json_text)
        except Exception:
            return None

    def to_dict(self) -> Dict[str, Any]:
        parsed = self.parse_json()
        result: Dict[str, Any] = {
            "type": self.object_type.to_dict(),
            "json_text": self.json_text,
        }
        if parsed is not None:
            result["data"] = parsed
        return result


@dataclass(slots=True)
class CommonInfo:
    """AssetBundleRequestOptions的通用信息"""

    timeout: int = 0
    redirect_limit: int = 0
    retry_count: int = 0
    asset_load_mode: AssetLoadMode = AssetLoadMode.RequestedAssetAndDependencies
    chunked_transfer: bool = False
    use_crc_for_cached_bundle: bool = False
    use_unity_web_request_for_local_bundles: bool = False
    clear_other_cached_versions_when_loaded: bool = False
    cache_probe_mode: CacheProbeMode = CacheProbeMode.CachedVersions
    version: int = 3  # 用于标识 JSON 中包含的字段版本（1/2/3）

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timeout": self.timeout,
            "redirect_limit": self.redirect_limit,
            "retry_count": self.retry_count,
            "asset_load_mode": int(self.asset_load_mode),
            "chunked_transfer": self.chunked_transfer,
            "use_crc_for_cached_bundle": self.use_crc_for_cached_bundle,
            "use_unity_web_request_for_local_bundles": self.use_unity_web_request_for_local_bundles,
            "clear_other_cached_versions_when_loaded": self.clear_other_cached_versions_when_loaded,
            "cache_probe_mode": int(self.cache_probe_mode),
            "version": self.version,
        }


@dataclass(slots=True)
class AssetBundleRequestOptions:
    """AssetBundle 请求配置（对应 AddressablesTools.Classes.AssetBundleRequestOptions）"""

    hash: str = ""
    crc: int = 0
    bundle_name: str = ""
    bundle_size: int = 0
    common_info: Optional[CommonInfo] = None

    @property
    def crc_hex(self) -> str:
        return f"0x{self.crc:08x}"

    @classmethod
    def from_json_dict(cls, obj_data: Dict[str, Any]) -> "AssetBundleRequestOptions":
        """从 JSON 字典构造 AssetBundleRequestOptions"""
        chunked = obj_data.get("m_ChunkedTransfer")
        load_mode = obj_data.get("m_AssetLoadMode")
        use_crc = obj_data.get("m_UseCrcForCachedBundles")
        if use_crc is None:
            use_crc = obj_data.get("m_UseCrcForCachedBundle")
        use_uwr = obj_data.get("m_UseUWRForLocalBundles")
        clear_other = obj_data.get("m_ClearOtherCachedVersionsWhenLoaded")

        if chunked is None:
            common_info_version = 1
        elif (
            load_mode is None
            and use_crc is None
            and use_uwr is None
            and clear_other is None
        ):
            common_info_version = 2
        else:
            common_info_version = 3

        raw_probe_mode = obj_data.get("m_CacheProbeMode")
        raw_crc = obj_data.get("m_Crc")
        raw_size = obj_data.get("m_BundleSize")
        raw_timeout = obj_data.get("m_Timeout")
        raw_redirect = obj_data.get("m_RedirectLimit")
        raw_retry = obj_data.get("m_RetryCount")

        common_info = CommonInfo(
            timeout=raw_timeout if raw_timeout is not None else 0,
            redirect_limit=raw_redirect if raw_redirect is not None else 0,
            retry_count=raw_retry if raw_retry is not None else 0,
            asset_load_mode=(
                AssetLoadMode.AllPackedAssetsAndDependencies
                if load_mode == 1
                else AssetLoadMode.RequestedAssetAndDependencies
            ),
            chunked_transfer=bool(chunked),
            use_crc_for_cached_bundle=bool(use_crc),
            use_unity_web_request_for_local_bundles=bool(use_uwr),
            clear_other_cached_versions_when_loaded=bool(clear_other),
            cache_probe_mode=(
                CacheProbeMode.IsVersionCached
                if raw_probe_mode == 1
                else CacheProbeMode.CachedVersions
            ),
            version=common_info_version,
        )

        return cls(
            hash=obj_data.get("m_Hash") or "",
            crc=raw_crc if raw_crc is not None else 0,
            bundle_name=obj_data.get("m_BundleName") or "",
            bundle_size=raw_size if raw_size is not None else 0,
            common_info=common_info,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "bundle_name": self.bundle_name,
            "bundle_size": self.bundle_size,
            "crc": self.crc_hex,
            "hash": self.hash,
            "common_info": self.common_info.to_dict() if self.common_info else None,
        }


@dataclass(slots=True)
class ProviderLoadRequestOptions:
    """ProviderLoadRequestOptions（Unity Addressables 通用加载选项）"""

    ignore_failures: bool = False
    web_request_timeout: int = 0
    local_cache_path: Optional[str] = None

    @classmethod
    def from_json_dict(cls, obj_data: Dict[str, Any]) -> "ProviderLoadRequestOptions":
        raw_timeout = obj_data.get("m_WebRequestTimeout")
        return cls(
            ignore_failures=bool(obj_data.get("m_IgnoreFailures") or False),
            web_request_timeout=int(raw_timeout) if raw_timeout is not None else 0,
            local_cache_path=obj_data.get("m_LocalCachePath"),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ignore_failures": self.ignore_failures,
            "web_request_timeout": self.web_request_timeout,
            "local_cache_path": self.local_cache_path,
        }


@dataclass(slots=True)
class WrappedSerializedObject:
    """带类型元信息的反序列化对象包装（对应 AddressablesTools.Catalog.WrappedSerializedObject）"""

    object_type: SerializedType
    obj: Any

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.object_type.to_dict(),
            "object": _serialize_value(self.obj),
        }


@dataclass(frozen=True, slots=True)
class UnknownSerializedObject:
    """二进制格式中未内置解码器的自定义对象占位（保留类型与偏移信息）"""

    assembly_name: Optional[str]
    class_name: str
    offset: int
    is_default: bool = False

    def __str__(self) -> str:
        prefix = f"{self.assembly_name}; " if self.assembly_name else ""
        return f"<{prefix}{self.class_name} @ 0x{self.offset:x}>"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": {
                "assembly_name": self.assembly_name,
                "class_name": self.class_name,
            },
            "offset": self.offset,
            "is_default": self.is_default,
        }


def _serialize_value(value: Any) -> Any:
    """将任意反序列化对象转换为可 JSON 序列化的结构"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize_value(v) for v in value]
    return str(value)


@dataclass(slots=True)
class AssetInfo:
    """资产信息（ResourceLocation）"""

    internal_id: str
    provider_id: str
    primary_key: str  # 唯一标识
    dependency_hash_code: int = 0
    dependency_key: Any = None  # JSON 格式使用：可以是字符串、整数、Hash128 等
    dependencies: Optional[List["AssetInfo"]] = None  # 二进制格式使用：直接引用依赖列表
    bundle_name: str = ""
    bundle_size: int = 0
    crc: str = ""
    hash: str = ""
    resource_type: Optional[SerializedType] = None
    data: Any = None
    hash_code: int = 0
    common_info: Optional[CommonInfo] = None  # AssetBundleRequestOptions的CommonInfo

    def apply_extra_data(self, obj_data: Any) -> None:
        """统一应用反序列化后的扩展数据，提取 AssetBundleRequestOptions 便捷字段"""
        self.data = obj_data
        inner = (
            obj_data.obj if isinstance(obj_data, WrappedSerializedObject) else obj_data
        )
        if isinstance(inner, AssetBundleRequestOptions):
            self.bundle_name = inner.bundle_name
            self.bundle_size = inner.bundle_size
            self.crc = inner.crc_hex
            self.hash = inner.hash
            self.common_info = inner.common_info

    def to_dict(self) -> Dict[str, Any]:
        """转换为可 JSON 序列化的字典"""
        asset_info: Dict[str, Any] = {
            "internal_id": self.internal_id,
            "provider_id": self.provider_id,
            "primary_key": self.primary_key,
            "dependency_hash_code": self.dependency_hash_code,
            "dependency_key": (
                str(self.dependency_key) if self.dependency_key is not None else None
            ),
            "bundle_name": self.bundle_name,
            "bundle_size": self.bundle_size,
            "crc": self.crc,
            "hash": self.hash,
            "hash_code": self.hash_code,
            "resource_type": (
                self.resource_type.to_dict() if self.resource_type else None
            ),
            "common_info": self.common_info.to_dict() if self.common_info else None,
            "data": _serialize_value(self.data),
        }
        if self.dependencies:
            asset_info["dependencies"] = [
                {
                    "internal_id": dep.internal_id,
                    "provider_id": dep.provider_id,
                    "primary_key": dep.primary_key,
                }
                for dep in self.dependencies
            ]
        return asset_info


class BinaryReader:
    """高性能二进制读取器（兼容 JSON V1 内部流与 Binary V1/V2/V3 Catalog）"""

    def __init__(self, data: Union[bytes, bytearray, memoryview]):
        self.data: bytes = data if isinstance(data, bytes) else bytes(data)
        self._len = len(self.data)
        self.position = 0
        self.version = 1

        # 按类型分离缓存，避免同一偏移不同类型冲突
        self.string_cache: Dict[Any, str] = {}
        self.offset_cache: Dict[int, List[int]] = {}
        self.type_cache: Dict[int, SerializedType] = {}
        self.common_info_cache: Dict[int, CommonInfo] = {}
        self.abro_cache: Dict[int, AssetBundleRequestOptions] = {}
        self.plro_cache: Dict[int, ProviderLoadRequestOptions] = {}
        self.resource_cache: Dict[int, AssetInfo] = {}
        self._json_type_cache: Dict[Tuple[str, str], Tuple[SerializedType, str]] = {}

    @property
    def pos(self) -> int:
        return self.position

    @pos.setter
    def pos(self, value: int) -> None:
        self.position = value

    def _check_bounds(self, offset: int, length: int) -> None:
        if offset < 0 or length < 0 or offset + length > self._len:
            raise EOFError(
                f"读取越界: offset={offset}, length={length}, buffer_len={self._len}"
            )

    def read(self, length: int) -> bytes:
        """读取指定长度的字节"""
        pos = self.position
        end = pos + length
        if length < 0 or pos < 0 or end > self._len:
            raise EOFError(
                f"读取越界: offset={pos}, length={length}, buffer_len={self._len}"
            )
        self.position = end
        return self.data[pos:end]

    @property
    def u8(self) -> int:
        """读取无符号8位整数"""
        pos = self.position
        if pos < 0 or pos >= self._len:
            raise EOFError(f"读取越界: offset={pos}, length=1, buffer_len={self._len}")
        self.position = pos + 1
        return self.data[pos]

    @property
    def i16(self) -> int:
        """读取有符号16位整数"""
        pos = self.position
        if pos < 0 or pos + 2 > self._len:
            raise EOFError(f"读取越界: offset={pos}, length=2, buffer_len={self._len}")
        self.position = pos + 2
        return _STRUCT_I16.unpack_from(self.data, pos)[0]

    @property
    def u16(self) -> int:
        """读取无符号16位整数"""
        pos = self.position
        if pos < 0 or pos + 2 > self._len:
            raise EOFError(f"读取越界: offset={pos}, length=2, buffer_len={self._len}")
        self.position = pos + 2
        return _STRUCT_U16.unpack_from(self.data, pos)[0]

    @property
    def u32(self) -> int:
        """读取无符号32位整数"""
        pos = self.position
        if pos < 0 or pos + 4 > self._len:
            raise EOFError(f"读取越界: offset={pos}, length=4, buffer_len={self._len}")
        self.position = pos + 4
        return _STRUCT_U32.unpack_from(self.data, pos)[0]

    @property
    def i32(self) -> int:
        """读取有符号32位整数"""
        pos = self.position
        if pos < 0 or pos + 4 > self._len:
            raise EOFError(f"读取越界: offset={pos}, length=4, buffer_len={self._len}")
        self.position = pos + 4
        return _STRUCT_I32.unpack_from(self.data, pos)[0]

    @property
    def i64(self) -> int:
        """读取有符号64位整数"""
        pos = self.position
        if pos < 0 or pos + 8 > self._len:
            raise EOFError(f"读取越界: offset={pos}, length=8, buffer_len={self._len}")
        self.position = pos + 8
        return _STRUCT_I64.unpack_from(self.data, pos)[0]

    @property
    def bool_val(self) -> bool:
        """读取布尔值"""
        return self.u8 != 0

    def str(self, length: int, encoding: str = "utf-8") -> str:
        """读取指定长度的字符串"""
        return self.read(length).decode(encoding, errors="replace")

    def read_string1(self) -> str:
        """读取 1 字节长度前缀的 ASCII 字符串（V1 序列化格式）"""
        length = self.u8
        return self.read(length).decode("ascii", errors="replace")

    def read_string4(self) -> str:
        """读取 4 字节 int32 长度前缀的 ASCII 字符串（V1 序列化格式）"""
        length = self.i32
        return self.read(length).decode("ascii", errors="replace")

    def read_string4_unicode(self) -> str:
        """读取 4 字节 int32 字节长度前缀的 UTF-16LE 字符串（V1 序列化格式）"""
        length = self.i32
        return self.read(length).decode("utf-16le", errors="replace")

    def decode_object_v1(self) -> Any:
        """解码 JSON Catalog 内部二进制流中的序列化对象（对应 SerializedObjectDecoder.DecodeV1）"""
        data = self.data
        pos = self.position
        total_len = self._len
        if pos < 0 or pos >= total_len:
            raise EOFError(f"读取越界: offset={pos}, length=1, buffer_len={total_len}")

        raw_type = data[pos]
        pos += 1

        if raw_type == 0:  # ObjectType.AsciiString
            if pos + 4 > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length=4, buffer_len={total_len}"
                )
            length = _STRUCT_I32.unpack_from(data, pos)[0]
            pos += 4
            end = pos + length
            if length < 0 or end > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length={length}, buffer_len={total_len}"
                )
            self.position = end
            return data[pos:end].decode("ascii", errors="replace")

        if raw_type == 1:  # ObjectType.UnicodeString
            if pos + 4 > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length=4, buffer_len={total_len}"
                )
            length = _STRUCT_I32.unpack_from(data, pos)[0]
            pos += 4
            end = pos + length
            if length < 0 or end > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length={length}, buffer_len={total_len}"
                )
            self.position = end
            return data[pos:end].decode("utf-16le", errors="replace")

        if raw_type == 2:  # ObjectType.UInt16
            if pos + 2 > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length=2, buffer_len={total_len}"
                )
            self.position = pos + 2
            return _STRUCT_U16.unpack_from(data, pos)[0]

        if raw_type == 3:  # ObjectType.UInt32
            if pos + 4 > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length=4, buffer_len={total_len}"
                )
            self.position = pos + 4
            return _STRUCT_U32.unpack_from(data, pos)[0]

        if raw_type == 4:  # ObjectType.Int32
            if pos + 4 > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length=4, buffer_len={total_len}"
                )
            self.position = pos + 4
            return _STRUCT_I32.unpack_from(data, pos)[0]

        if raw_type == 5:  # ObjectType.Hash128
            if pos >= total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length=1, buffer_len={total_len}"
                )
            length = data[pos]
            pos += 1
            end = pos + length
            if end > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length={length}, buffer_len={total_len}"
                )
            self.position = end
            return Hash128(data[pos:end].decode("ascii", errors="replace"))

        if raw_type == 6:  # ObjectType.Type
            if pos >= total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length=1, buffer_len={total_len}"
                )
            length = data[pos]
            pos += 1
            end = pos + length
            if end > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length={length}, buffer_len={total_len}"
                )
            self.position = end
            return TypeReference(data[pos:end].decode("ascii", errors="replace"))

        if raw_type == 7:  # ObjectType.JsonObject
            if pos >= total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length=1, buffer_len={total_len}"
                )
            asm_len = data[pos]
            pos += 1
            asm_end = pos + asm_len
            if asm_end >= total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length={asm_len}, buffer_len={total_len}"
                )
            assembly_name = data[pos:asm_end].decode("ascii", errors="replace")

            cls_len = data[asm_end]
            pos = asm_end + 1
            cls_end = pos + cls_len
            if cls_end + 4 > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length={cls_len}, buffer_len={total_len}"
                )
            class_name = data[pos:cls_end].decode("ascii", errors="replace")

            json_len = _STRUCT_I32.unpack_from(data, cls_end)[0]
            pos = cls_end + 4
            json_end = pos + json_len
            if json_len < 0 or json_end > total_len:
                raise EOFError(
                    f"读取越界: offset={pos}, length={json_len}, buffer_len={total_len}"
                )
            self.position = json_end
            json_text = data[pos:json_end].decode("utf-16le", errors="replace")

            type_key = (assembly_name, class_name)
            cached_type = self._json_type_cache.get(type_key)
            if cached_type is None:
                serialized_type = SerializedType(
                    assembly_name=assembly_name,
                    class_name=class_name,
                )
                match_name = serialized_type.get_match_name(1)
                cached_type = (serialized_type, match_name)
                self._json_type_cache[type_key] = cached_type
            else:
                serialized_type, match_name = cached_type

            if match_name in _ABRO_MATCH_NAMES:
                try:
                    parsed = json.loads(json_text)
                except Exception:
                    parsed = None
                if isinstance(parsed, dict):
                    return WrappedSerializedObject(
                        serialized_type,
                        AssetBundleRequestOptions.from_json_dict(parsed),
                    )
            elif match_name in _PLRO_MATCH_NAMES:
                try:
                    parsed = json.loads(json_text)
                except Exception:
                    parsed = None
                if isinstance(parsed, dict):
                    return WrappedSerializedObject(
                        serialized_type,
                        ProviderLoadRequestOptions.from_json_dict(parsed),
                    )
            return ClassJsonObject(serialized_type, json_text)

        self.position = pos
        return None

    # ---- 以下随机访问方法均以显式 offset 读取，不破坏顺序读取游标 self.position ----

    def read_basic_string(self, offset: int, unicode: bool) -> str:
        """读取基本字符串（长度存放在 offset - 4 处）"""
        if offset < 4 or offset > self._len:
            raise ValueError(f"无效的字符串偏移: {offset}")
        length = _STRUCT_I32.unpack_from(self.data, offset - 4)[0]
        end = offset + length
        if length < 0 or end > self._len:
            raise EOFError(
                f"读取越界: offset={offset}, length={length}, buffer_len={self._len}"
            )
        return self.data[offset:end].decode(
            "utf-16le" if unicode else "ascii", errors="replace"
        )

    def read_dynamic_string(self, offset: int, sep: str) -> str:
        """读取动态拼接字符串链表"""
        parts: List[str] = []
        visited: Set[int] = set()
        curr_offset = offset

        while True:
            if curr_offset in visited:
                raise ValueError(f"检测到动态字符串链表循环引用: offset={curr_offset}")
            visited.add(curr_offset)

            self._check_bounds(curr_offset, 8)
            part_string_offset, next_part_offset = _STRUCT_U32x2.unpack_from(
                self.data, curr_offset
            )
            part = self.read_encoded_string(part_string_offset)
            parts.append(part if part is not None else "")

            if next_part_offset == NULL_OFFSET:
                break
            curr_offset = next_part_offset & OFFSET_MASK

        if len(parts) == 1:
            return parts[0]

        if self.version <= 1:
            return sep.join(parts)
        parts.reverse()
        return sep.join(parts)

    def read_encoded_string(
        self, encoded_offset: int, sep: str = "\0"
    ) -> Optional[str]:
        """读取编码字符串（支持 ASCII / UTF-16LE / 动态分段字符串）"""
        if encoded_offset == NULL_OFFSET or encoded_offset == ALT_NULL_OFFSET:
            return None

        dynamic_string = (encoded_offset & DYNAMIC_STRING_FLAG) != 0 and sep != "\0"
        cache_key: Any = (encoded_offset, sep) if dynamic_string else encoded_offset
        cached = self.string_cache.get(cache_key)
        if cached is not None:
            return cached

        unicode = (encoded_offset & UNICODE_STRING_FLAG) != 0
        offset = encoded_offset & OFFSET_MASK

        if dynamic_string:
            result = self.read_dynamic_string(offset, sep)
        else:
            result = self.read_basic_string(offset, unicode)

        self.string_cache[cache_key] = result
        return result

    def read_offset_array(self, offset: int) -> List[int]:
        """读取 uint32 偏移数组（字节长度存放在 offset - 4 处）"""
        if offset == NULL_OFFSET:
            return []

        cached = self.offset_cache.get(offset)
        if cached is not None:
            return cached

        if offset < 4:
            raise ValueError(f"无效的偏移数组位置: {offset}")
        self._check_bounds(offset - 4, 4)
        byte_size = _STRUCT_I32.unpack_from(self.data, offset - 4)[0]

        if byte_size < 0 or byte_size % 4 != 0:
            raise ValueError(f"数组字节大小必须为非负且为4的倍数，实际值: {byte_size}")

        self._check_bounds(offset, byte_size)
        elem_count = byte_size // 4
        if elem_count == 0:
            result: List[int] = []
        else:
            result = list(struct.unpack_from(f"<{elem_count}I", self.data, offset))

        self.offset_cache[offset] = result
        return result

    def read_serialized_type(self, offset: int) -> Optional[SerializedType]:
        """读取序列化类型（带缓存；v3 核心库类型的 assembly_name 为 None）"""
        if offset == NULL_OFFSET:
            return None

        cached = self.type_cache.get(offset)
        if cached is not None:
            return cached

        self._check_bounds(offset, 8)
        assembly_name_offset, class_name_offset = _STRUCT_U32x2.unpack_from(
            self.data, offset
        )

        result = SerializedType(
            assembly_name=self.read_encoded_string(assembly_name_offset, "."),
            class_name=self.read_encoded_string(class_name_offset, ".") or "",
        )
        self.type_cache[offset] = result
        return result

    def read_object_initialization_data(self, offset: int) -> ObjectInitializationData:
        """读取对象初始化数据"""
        if offset == NULL_OFFSET:
            return ObjectInitializationData()

        self._check_bounds(offset, 12)
        id_offset, object_type_offset, data_offset = _STRUCT_U32x3.unpack_from(
            self.data, offset
        )

        return ObjectInitializationData(
            id=self.read_encoded_string(id_offset) or "",
            data=self.read_encoded_string(data_offset) or "",
            object_type=self.read_serialized_type(object_type_offset),
        )

    def read_hash128(self, offset: int) -> str:
        """读取 Unity Hash128 并返回 32 位小写十六进制字符串。

        Unity 内存布局按小端序直接存储 16 字节（等同于按 <IIII 打包 4 个 uint32），
        Hash128.ToString() 按原始字节序直接输出十六进制。
        """
        if offset == 0 or offset == NULL_OFFSET:
            return ""

        self._check_bounds(offset, 16)
        return self.data[offset : offset + 16].hex()

    def read_common_info(self, offset: int) -> Optional[CommonInfo]:
        """读取 AssetBundleRequestOptions.CommonInfo（带缓存）"""
        if offset == 0 or offset == NULL_OFFSET:
            return None

        cached = self.common_info_cache.get(offset)
        if cached is not None:
            return cached

        self._check_bounds(offset, 8)
        timeout, redirect_limit, retry_count, flags = _STRUCT_COMMON_INFO.unpack_from(
            self.data, offset
        )

        info = CommonInfo(
            timeout=timeout,
            redirect_limit=redirect_limit,
            retry_count=retry_count,
            asset_load_mode=(
                AssetLoadMode.AllPackedAssetsAndDependencies
                if (flags & 1) != 0
                else AssetLoadMode.RequestedAssetAndDependencies
            ),
            chunked_transfer=(flags & 2) != 0,
            use_crc_for_cached_bundle=(flags & 4) != 0,
            use_unity_web_request_for_local_bundles=(flags & 8) != 0,
            clear_other_cached_versions_when_loaded=(flags & 16) != 0,
            cache_probe_mode=(
                CacheProbeMode.IsVersionCached
                if (flags & 32) != 0
                else CacheProbeMode.CachedVersions
            ),
            version=3,
        )
        self.common_info_cache[offset] = info
        return info

    def read_asset_bundle_request_options(
        self, offset: int
    ) -> AssetBundleRequestOptions:
        """读取 AssetBundleRequestOptions（带缓存）"""
        cached = self.abro_cache.get(offset)
        if cached is not None:
            return cached

        self._check_bounds(offset, 20)
        (
            hash_offset,
            bundle_name_offset,
            crc,
            bundle_size,
            common_info_offset,
        ) = _STRUCT_U32x5.unpack_from(self.data, offset)

        result = AssetBundleRequestOptions(
            hash=self.read_hash128(hash_offset),
            crc=crc,
            bundle_name=self.read_encoded_string(bundle_name_offset, "_") or "",
            bundle_size=bundle_size,
            common_info=self.read_common_info(common_info_offset),
        )
        self.abro_cache[offset] = result
        return result

    def read_provider_load_request_options(
        self, offset: int
    ) -> ProviderLoadRequestOptions:
        """读取 ProviderLoadRequestOptions（带缓存）"""
        cached = self.plro_cache.get(offset)
        if cached is not None:
            return cached

        self._check_bounds(offset, 12)
        ignore_failures, request_timeout, local_cache_path_offset = (
            _STRUCT_PLRO.unpack_from(self.data, offset)
        )
        result = ProviderLoadRequestOptions(
            ignore_failures=ignore_failures != 0,
            web_request_timeout=request_timeout,
            local_cache_path=self.read_encoded_string(local_cache_path_offset, "/"),
        )
        self.plro_cache[offset] = result
        return result

    def decode_object(self, offset: int) -> Any:
        """解码二进制对象（兼容 Binary V1 / V2 / V3）"""
        if offset == NULL_OFFSET:
            return None

        self._check_bounds(offset, 8)
        type_name_offset, object_offset = _STRUCT_U32x2.unpack_from(self.data, offset)

        is_default_object = object_offset == NULL_OFFSET
        if type_name_offset == 0 or type_name_offset == NULL_OFFSET:
            return None

        serialized_type = self.read_serialized_type(type_name_offset)
        if not serialized_type:
            return None

        match_name = serialized_type.get_match_name(self.version)

        if match_name in _INT_MATCH_NAMES:
            if is_default_object:
                return 0
            self._check_bounds(object_offset, 4)
            return _STRUCT_I32.unpack_from(self.data, object_offset)[0]

        if match_name in _LONG_MATCH_NAMES:
            if is_default_object:
                return 0
            self._check_bounds(object_offset, 8)
            return _STRUCT_I64.unpack_from(self.data, object_offset)[0]

        if match_name in _BOOL_MATCH_NAMES:
            if is_default_object:
                return False
            self._check_bounds(object_offset, 1)
            return self.data[object_offset] != 0

        if match_name in _STRING_MATCH_NAMES:
            if is_default_object:
                return ""
            self._check_bounds(object_offset, 6)
            string_offset, sep_code = _STRUCT_STR_REMAP.unpack_from(
                self.data, object_offset
            )
            return self.read_encoded_string(string_offset, chr(sep_code))

        if match_name in _HASH128_MATCH_NAMES:
            if is_default_object:
                return None
            return Hash128(self.read_hash128(object_offset))

        if match_name in _ABRO_MATCH_NAMES:
            if is_default_object:
                return None
            return WrappedSerializedObject(
                serialized_type, self.read_asset_bundle_request_options(object_offset)
            )

        if match_name in _PLRO_MATCH_NAMES:
            if is_default_object:
                return None
            return WrappedSerializedObject(
                serialized_type,
                self.read_provider_load_request_options(object_offset),
            )

        return UnknownSerializedObject(
            assembly_name=serialized_type.assembly_name,
            class_name=serialized_type.class_name,
            offset=object_offset,
            is_default=is_default_object,
        )


class UnityCatalogReader:
    """Unity Addressables Catalog 读取器（支持 JSON v1-v3 与 Binary v1-v3）"""

    def __init__(
        self,
        catalog_data: Union[str, os.PathLike, bytes, bytearray],
        verbose: bool = True,
    ):
        """
        初始化 catalog 读取器

        Args:
            catalog_data: catalog 文件路径（str / PathLike）或字节流数据（bytes），支持 JSON 和二进制格式
            verbose: 是否输出解析进度日志
        """
        if isinstance(catalog_data, (bytes, bytearray)):
            self.catalog_path: Optional[str] = None
            self.catalog_bytes: Optional[bytes] = bytes(catalog_data)
        elif isinstance(catalog_data, (str, os.PathLike)):
            self.catalog_path = os.fspath(catalog_data)
            self.catalog_bytes = None
        else:
            raise TypeError(
                f"catalog_data 必须是路径或字节流，收到: {type(catalog_data).__name__}"
            )

        self.verbose = verbose
        self.file_type: CatalogFileType = CatalogFileType.NONE
        self.locator_id: str = ""
        self.build_result_hash: str = ""
        self.version: int = 0
        self.write_compact: bool = False
        self.instance_provider_data: Optional[ObjectInitializationData] = None
        self.scene_provider_data: Optional[ObjectInitializationData] = None
        self.resource_provider_data: List[ObjectInitializationData] = []
        self.resources: Dict[Any, List[AssetInfo]] = {}

        file_type, detail = self._detect_file_type_with_detail()
        self.file_type = file_type

        if file_type == CatalogFileType.JSON:
            self._log("json格式catalog文件")
            self._load_json_catalog()
        elif file_type == CatalogFileType.BINARY:
            self._log("二进制格式catalog文件")
            self._load_binary_catalog()
        else:
            raise ValueError(detail or "不支持的catalog文件类型")

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    @staticmethod
    def _inspect_header_bytes(head: bytes) -> Tuple[CatalogFileType, str]:
        """检查文件头部字节判断 Catalog 类型"""
        if len(head) < 4:
            return CatalogFileType.NONE, "catalog数据长度不足4字节"

        magic = _STRUCT_U32.unpack_from(head, 0)[0]
        if magic == BINARY_MAGIC_LE or magic == BINARY_MAGIC_BE:
            return CatalogFileType.BINARY, ""

        if head.startswith(b"UnityFS"):
            return (
                CatalogFileType.NONE,
                "检测到 UnityFS AssetBundle 文件，请先提取其中的 TextAsset 后再解析",
            )

        # 跳过可选的 UTF-8 BOM 和前导空白后检查是否为 JSON 对象 '{'
        idx = 3 if head.startswith(b"\xef\xbb\xbf") else 0
        while idx < len(head) and head[idx] in (0x20, 0x09, 0x0D, 0x0A):
            idx += 1

        if idx < len(head) and head[idx] == ord("{"):
            return CatalogFileType.JSON, ""

        return (
            CatalogFileType.NONE,
            "不支持的catalog文件类型（既非二进制格式也非JSON对象）",
        )

    def _detect_file_type_with_detail(self) -> Tuple[CatalogFileType, str]:
        try:
            if self.catalog_bytes is not None:
                return self._inspect_header_bytes(self.catalog_bytes[:1024])
            assert self.catalog_path is not None
            with open(self.catalog_path, "rb") as f:
                head = f.read(1024)
            return self._inspect_header_bytes(head)
        except OSError as e:
            return CatalogFileType.NONE, f"读取catalog文件失败: {e}"

    def _detect_file_type(self) -> CatalogFileType:
        """检测catalog文件类型"""
        return self._detect_file_type_with_detail()[0]

    def _load_json_catalog(self) -> None:
        """加载JSON格式的catalog文件"""
        if self.catalog_bytes is not None:
            json_str = self.catalog_bytes.decode("utf-8-sig")
            catalog_data = json.loads(json_str)
        else:
            assert self.catalog_path is not None
            with open(self.catalog_path, "r", encoding="utf-8-sig") as f:
                catalog_data = json.load(f)

        self.locator_id = catalog_data.get("m_LocatorId") or ""
        self.build_result_hash = catalog_data.get("m_BuildResultHash") or ""
        self.version = 0

        self._log(f"Catalog版本: {self.version}")
        self._log(f"定位器ID: {self.locator_id}")

        self._parse_json_provider_data(catalog_data)
        self._parse_json_resources(catalog_data)

    @staticmethod
    def _parse_json_object_init_data(
        raw: Optional[Dict[str, Any]],
    ) -> Optional[ObjectInitializationData]:
        if not raw:
            return None
        obj_type_data = raw.get("m_ObjectType")
        return ObjectInitializationData(
            id=raw.get("m_Id") or "",
            object_type=(
                SerializedType(
                    assembly_name=obj_type_data.get("m_AssemblyName"),
                    class_name=obj_type_data.get("m_ClassName") or "",
                )
                if obj_type_data
                else None
            ),
            data=raw.get("m_Data") or "",
        )

    def _parse_json_provider_data(self, catalog_data: Dict[str, Any]) -> None:
        """解析JSON格式的Provider数据"""
        self.instance_provider_data = self._parse_json_object_init_data(
            catalog_data.get("m_InstanceProviderData")
        )
        self.scene_provider_data = self._parse_json_object_init_data(
            catalog_data.get("m_SceneProviderData")
        )

        self.resource_provider_data = []
        for provider_data in catalog_data.get("m_ResourceProviderData") or []:
            parsed = self._parse_json_object_init_data(provider_data)
            if parsed is not None:
                self.resource_provider_data.append(parsed)

    def _parse_json_resources(self, catalog_data: Dict[str, Any]) -> None:
        """解析JSON格式的资源数据"""
        key_data = base64.b64decode(catalog_data.get("m_KeyDataString") or "")
        entry_data = base64.b64decode(catalog_data.get("m_EntryDataString") or "")
        extra_data = base64.b64decode(catalog_data.get("m_ExtraDataString") or "")
        bucket_data = base64.b64decode(catalog_data.get("m_BucketDataString") or "")

        kds = BinaryReader(key_data)
        eds = BinaryReader(entry_data)
        xds = BinaryReader(extra_data)
        bds = BinaryReader(bucket_data)

        # 解析 Bucket 数据
        buckets: List[Tuple[int, List[int]]] = []
        if len(bucket_data) >= 4:
            bucket_count = bds.i32
            b_pos = bds.pos
            b_view = bds.data
            for _ in range(bucket_count):
                offset, entry_count = _STRUCT_I32x2.unpack_from(b_view, b_pos)
                b_pos += 8
                if entry_count > 0:
                    entries = list(
                        struct.unpack_from(f"<{entry_count}i", b_view, b_pos)
                    )
                    b_pos += entry_count * 4
                else:
                    entries = []
                buckets.append((offset, entries))
            bds.pos = b_pos

        # 解析 Key 数据（使用完整的 DecodeV1）
        keys: List[Any] = []
        if len(key_data) >= 4:
            key_count = kds.i32
            for i in range(key_count):
                if i < len(buckets):
                    kds.pos = buckets[i][0]
                key_val = kds.decode_object_v1()
                if key_val is None:
                    key_val = f"key_{i}"
                keys.append(key_val)

        internal_ids: List[str] = catalog_data.get("m_InternalIds") or []
        internal_id_prefixes: List[str] = catalog_data.get("m_InternalIdPrefixes") or []
        self.write_compact = len(internal_id_prefixes) > 0
        provider_ids: List[str] = catalog_data.get("m_ProviderIds") or []

        resource_types: List[SerializedType] = [
            SerializedType(
                assembly_name=rt_data.get("m_AssemblyName"),
                class_name=rt_data.get("m_ClassName") or "",
            )
            for rt_data in (catalog_data.get("m_resourceTypes") or [])
        ]

        legacy_keys: Optional[List[str]] = catalog_data.get("m_Keys", None)

        entry_count = eds.i32 if len(entry_data) >= 4 else 0
        self._log(f"找到 {entry_count} 个资源组")

        locations: List[AssetInfo] = []
        has_prefixes = bool(internal_id_prefixes)
        prefix_count = len(internal_id_prefixes)
        internal_id_count = len(internal_ids)
        provider_id_count = len(provider_ids)
        key_total = len(keys)
        legacy_key_count = len(legacy_keys) if legacy_keys is not None else 0
        resource_type_count = len(resource_types)

        e_pos = eds.pos
        e_view = eds.data
        extra_len = len(extra_data)
        extra_cache: Dict[int, Any] = {}
        for i in range(entry_count):
            ii, pi, dki, dh, di, pk, rt = _STRUCT_I32x7.unpack_from(e_view, e_pos)
            e_pos += 28

            internal_id = internal_ids[ii] if 0 <= ii < internal_id_count else ""
            if has_prefixes:
                split_idx = internal_id.find("#")
                if split_idx > 0:
                    prefix_str = internal_id[:split_idx]
                    if prefix_str.isascii() and prefix_str.isdigit():
                        prefix_idx = int(prefix_str)
                        if prefix_idx < prefix_count:
                            internal_id = (
                                internal_id_prefixes[prefix_idx]
                                + internal_id[split_idx + 1 :]
                            )

            provider_id = provider_ids[pi] if 0 <= pi < provider_id_count else ""

            if legacy_keys is not None:
                raw_pk: Any = (
                    legacy_keys[pk] if 0 <= pk < legacy_key_count else f"key_{i}"
                )
            else:
                raw_pk = keys[pk] if 0 <= pk < key_total else f"key_{i}"
            primary_key = raw_pk if isinstance(raw_pk, str) else str(raw_pk)

            dependency_key = keys[dki] if 0 <= dki < key_total else None
            resource_type = (
                resource_types[rt] if 0 <= rt < resource_type_count else None
            )

            obj_data = None
            if 0 <= di < extra_len:
                if di in extra_cache:
                    obj_data = extra_cache[di]
                else:
                    xds.pos = di
                    obj_data = xds.decode_object_v1()
                    extra_cache[di] = obj_data

            asset = AssetInfo(
                internal_id=internal_id,
                provider_id=provider_id,
                primary_key=primary_key,
                dependency_hash_code=dh,
                dependency_key=dependency_key,
                dependencies=None,
                resource_type=resource_type,
                hash_code=hash(internal_id) * 31 + hash(provider_id),
            )
            if obj_data is not None:
                asset.apply_extra_data(obj_data)

            locations.append(asset)
        eds.pos = e_pos

        location_count = len(locations)
        self.resources = {}
        for i, (_, bucket_entries) in enumerate(buckets):
            if i < key_total:
                bucket_key = keys[i]
                bucket_locations = [
                    locations[entry_idx]
                    for entry_idx in bucket_entries
                    if 0 <= entry_idx < location_count
                ]
                self.resources[bucket_key] = bucket_locations

        total_locations = sum(len(locs) for locs in self.resources.values())
        self._log(
            f"解析完成，共 {len(self.resources)} 个资源键，{total_locations} 个资源位置"
        )

    def _load_binary_catalog(self) -> None:
        """加载二进制格式的catalog文件（支持 v1 / v2 / v3）"""
        if self.catalog_bytes is not None:
            binary_data = self.catalog_bytes
        else:
            assert self.catalog_path is not None
            with open(self.catalog_path, "rb") as f:
                binary_data = f.read()

        reader = BinaryReader(binary_data)

        magic = reader.u32
        if magic == BINARY_MAGIC_BE:
            raise NotImplementedError("不支持大端序二进制catalog文件")
        if magic != BINARY_MAGIC_LE:
            raise ValueError(f"无效的二进制catalog魔数: 0x{magic:08x}")

        version = reader.i32
        if version < 1 or version > 3:
            raise ValueError(f"不支持的二进制版本: {version} (仅支持版本 1-3)")

        reader.version = version

        keys_offset = reader.u32
        id_offset = reader.u32
        instance_provider_offset = reader.u32
        scene_provider_offset = reader.u32
        init_objects_array_offset = reader.u32

        # 版本 1 的早期子版本（如 1.21.18）头部仅 32 字节，不含 BuildResultHashOffset
        if version == 1 and keys_offset == 0x20:
            build_result_hash_offset = NULL_OFFSET
        else:
            build_result_hash_offset = reader.u32

        self.locator_id = (
            "" if id_offset == 0 else (reader.read_encoded_string(id_offset) or "")
        )
        self.build_result_hash = (
            ""
            if build_result_hash_offset == 0
            else (reader.read_encoded_string(build_result_hash_offset) or "")
        )
        self.version = version

        self._log(f"Catalog版本: {version}")
        self._log(f"定位器ID: {self.locator_id}")

        self.instance_provider_data = reader.read_object_initialization_data(
            instance_provider_offset
        )
        self.scene_provider_data = reader.read_object_initialization_data(
            scene_provider_offset
        )

        resource_provider_offsets = reader.read_offset_array(init_objects_array_offset)
        self.resource_provider_data = [
            reader.read_object_initialization_data(rp_offset)
            for rp_offset in resource_provider_offsets
        ]

        self._parse_binary_resources(reader, keys_offset)

    def _decode_binary_object(self, reader: BinaryReader, offset: int) -> Any:
        """解码二进制对象（兼容 v1/v2/v3）"""
        return reader.decode_object(offset)

    # 兼容旧方法名
    _decode_binary_object_v2 = _decode_binary_object

    def _parse_binary_resources(self, reader: BinaryReader, keys_offset: int) -> None:
        key_location_offsets = reader.read_offset_array(keys_offset)
        if len(key_location_offsets) % 2 != 0:
            raise ValueError(
                f"资源键偏移表长度必须为偶数，实际值: {len(key_location_offsets)}"
            )

        total_groups = len(key_location_offsets) // 2
        self._log(f"找到 {total_groups} 个资源组")

        self.resources = {}
        total_locations = 0

        for i in range(0, len(key_location_offsets), 2):
            group_index = i // 2
            try:
                key_offset = key_location_offsets[i]
                location_list_offset = key_location_offsets[i + 1]

                key = reader.decode_object(key_offset)
                if key is None:
                    key = f"key_{group_index}"

                location_offsets = reader.read_offset_array(location_list_offset)
                locations: List[AssetInfo] = []

                for location_offset in location_offsets:
                    try:
                        location = self._read_binary_resource_location(
                            reader, location_offset
                        )
                        if location is not None:
                            locations.append(location)
                    except Exception as e:
                        self._log(
                            f"警告: 解析资源位置失败 (group={group_index}, offset=0x{location_offset:x}): {e}"
                        )

                self.resources[key] = locations
                total_locations += len(locations)
            except Exception as e:
                self._log(f"处理资源组 {group_index} 失败: {e}")

        self._log(
            f"解析完成，共 {len(self.resources)} 个资源键，{total_locations} 个资源位置"
        )

    def _read_binary_resource_location(
        self, reader: BinaryReader, offset: int
    ) -> Optional[AssetInfo]:
        """读取二进制格式的资源位置，返回 AssetInfo 对象"""
        if offset == NULL_OFFSET:
            return None

        cached = reader.resource_cache.get(offset)
        if cached is not None:
            return cached

        reader._check_bounds(offset, 28)
        (
            primary_key_offset,
            internal_id_offset,
            provider_id_offset,
            dependencies_offset,
            dependency_hash_code,
            data_offset,
            type_offset,
        ) = _STRUCT_LOC_BIN.unpack_from(reader.data, offset)

        primary_key = (
            reader.read_encoded_string(primary_key_offset, "/") or f"res_{offset}"
        )
        internal_id = reader.read_encoded_string(internal_id_offset, "/") or ""
        provider_id = reader.read_encoded_string(provider_id_offset, ".") or ""
        resource_type = reader.read_serialized_type(type_offset)
        data = reader.decode_object(data_offset)

        dependencies: List[AssetInfo] = []
        asset = AssetInfo(
            internal_id=internal_id,
            provider_id=provider_id,
            primary_key=primary_key,
            dependency_hash_code=dependency_hash_code,
            dependency_key=None,
            dependencies=dependencies,
            resource_type=resource_type,
            hash_code=hash(internal_id) * 31 + hash(provider_id),
        )
        if data is not None:
            asset.apply_extra_data(data)

        # 先写入缓存再递归解析依赖，避免循环依赖导致无限递归
        reader.resource_cache[offset] = asset

        if dependencies_offset != NULL_OFFSET:
            dependency_offsets = reader.read_offset_array(dependencies_offset)
            for dep_offset in dependency_offsets:
                try:
                    dep_asset = self._read_binary_resource_location(reader, dep_offset)
                    if dep_asset is not None:
                        dependencies.append(dep_asset)
                except Exception as e:
                    self._log(
                        f"警告: 解析依赖位置失败 (parent=0x{offset:x}, dep=0x{dep_offset:x}): {e}"
                    )

        return asset

    def get_dependencies(self, asset: AssetInfo) -> List[AssetInfo]:
        """统一获取资产的依赖列表（自动兼容 Binary dependencies 与 JSON dependency_key）"""
        if asset.dependencies is not None:
            return asset.dependencies
        if asset.dependency_key is not None:
            return self.resources.get(asset.dependency_key, [])
        return []

    def get_all_locations(
        self, include_dependencies: bool = False, unique: bool = False
    ) -> List[AssetInfo]:
        """获取所有资源位置的扁平列表

        Args:
            include_dependencies: 是否递归包含二进制格式中仅挂载在 dependencies 下的位置
            unique: 是否按对象身份去重
        """
        all_locations: List[AssetInfo] = []
        seen: Optional[Set[int]] = set() if (unique or include_dependencies) else None

        def _append(loc: AssetInfo) -> None:
            if seen is not None:
                obj_id = id(loc)
                if obj_id in seen:
                    return
                seen.add(obj_id)
            all_locations.append(loc)
            if include_dependencies and loc.dependencies:
                for dep in loc.dependencies:
                    _append(dep)

        for locations in self.resources.values():
            for loc in locations:
                _append(loc)
        return all_locations

    def get_asset_list(self) -> List[Dict[str, Any]]:
        """获取详细的资产列表（扁平化）"""
        return [asset.to_dict() for asset in self.get_all_locations()]

    def get_resources_dict(self) -> Dict[str, List[Dict[str, Any]]]:
        """获取资源字典（保持 key -> locations 结构）"""
        return {
            str(key): [asset.to_dict() for asset in locations]
            for key, locations in self.resources.items()
        }

    def export_to_json(
        self,
        output_path: Union[str, os.PathLike] = "assets.json",
        flat_structure: bool = True,
    ) -> str:
        """
        导出所有资产信息到JSON文件

        Args:
            output_path: 输出文件路径
            flat_structure: True=扁平化资产列表, False=保持key->locations结构
        """
        output_str = os.fspath(output_path)

        provider_stats: Dict[str, int] = {}
        total_locations = 0
        for locations in self.resources.values():
            total_locations += len(locations)
            for asset in locations:
                pid = asset.provider_id
                provider_type = pid.rsplit(".", 1)[-1] if "." in pid else pid
                provider_stats[provider_type] = provider_stats.get(provider_type, 0) + 1

        assets_data: Any = (
            self.get_asset_list() if flat_structure else self.get_resources_dict()
        )

        export_data = {
            "catalog_info": {
                "version": self.version,
                "file_type": self.file_type.name.lower(),
                "locator_id": self.locator_id,
                "build_result_hash": self.build_result_hash,
                "total_resource_keys": len(self.resources),
                "total_locations": total_locations,
                "export_timestamp": datetime.now().isoformat(),
                "structure_type": "flat" if flat_structure else "grouped",
            },
            "provider_data": {
                "instance_provider": (
                    self.instance_provider_data.to_dict()
                    if self.instance_provider_data
                    else None
                ),
                "scene_provider": (
                    self.scene_provider_data.to_dict()
                    if self.scene_provider_data
                    else None
                ),
                "resource_providers": [
                    rp.to_dict() for rp in self.resource_provider_data
                ],
            },
            "statistics": {"provider_types": provider_stats},
            "assets" if flat_structure else "resources": assets_data,
        }
        with open(output_str, "w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2)

        self._log(f"已保存到{output_str}")
        return output_str


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unity Addressables Catalog 读取与导出工具（支持 JSON 及 Binary v1/v2/v3）"
    )
    parser.add_argument("catalog_path", help="catalog 文件路径（.json 或 .bin）")
    parser.add_argument(
        "output_path",
        nargs="?",
        default="assets.json",
        help="输出 JSON 文件名（默认: assets.json）",
    )
    parser.add_argument(
        "--grouped",
        action="store_true",
        help="按 key -> locations 分组结构导出（默认扁平列表）",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="静默模式，不打印解析进度信息",
    )
    args = parser.parse_args(argv)

    reader = UnityCatalogReader(args.catalog_path, verbose=not args.quiet)
    reader.export_to_json(args.output_path, flat_structure=not args.grouped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
