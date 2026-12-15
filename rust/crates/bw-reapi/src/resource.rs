use bw_cas::{BlobKey, DigestAlgorithm};
use bw_proto::reapi::compressor;
use tonic::Status;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Compression {
    Identity,
    Zstd,
}

impl Compression {
    pub fn from_proto(v: i32) -> Result<Self, Status> {
        match compressor::Value::try_from(v) {
            Ok(compressor::Value::Identity) => Ok(Self::Identity),
            Ok(compressor::Value::Zstd) => Ok(Self::Zstd),
            _ => Err(Status::unimplemented(format!("unsupported compressor: {v}"))),
        }
    }

    pub fn decode(self, data: &[u8]) -> Result<Vec<u8>, Status> {
        match self {
            Self::Identity => Ok(data.to_vec()),
            Self::Zstd => zstd::stream::decode_all(data)
                .map_err(|e| Status::invalid_argument(format!("zstd decode failed: {e}"))),
        }
    }

    pub fn encode(self, data: &[u8]) -> Result<Vec<u8>, Status> {
        match self {
            Self::Identity => Ok(data.to_vec()),
            Self::Zstd => zstd::stream::encode_all(data, 3)
                .map_err(|e| Status::internal(format!("zstd encode failed: {e}"))),
        }
    }
}

#[derive(Debug, Clone)]
pub struct ParsedResource {
    pub instance_name: String,
    pub compression: Compression,
    pub key: BlobKey,
}

/// Parse REAPI v2 ByteStream resource names for both Read and Write:
///   [instance/]blobs/[digest_fn/]<hash>/<size>
///   [instance/]compressed-blobs/zstd/[digest_fn/]<hash>/<size>
///   [instance/]uploads/<uuid>/blobs/[digest_fn/]<hash>/<size>[/...]
///   [instance/]uploads/<uuid>/compressed-blobs/zstd/[digest_fn/]<hash>/<size>[/...]
pub fn parse_resource_name(resource: &str) -> Result<ParsedResource, Status> {
    let parts: Vec<&str> = resource.split('/').filter(|s| !s.is_empty()).collect();
    if parts.is_empty() {
        return Err(Status::invalid_argument("empty resource_name"));
    }

    let (marker_idx, compression) = if let Some(i) = parts.iter().position(|&p| p == "compressed-blobs") {
        let comp_name = parts
            .get(i + 1)
            .ok_or_else(|| Status::invalid_argument("missing compressor name"))?;
        let comp = match comp_name.to_ascii_lowercase().as_str() {
            "zstd" => Compression::Zstd,
            "identity" => Compression::Identity,
            other => {
                return Err(Status::unimplemented(format!(
                    "unsupported bytestream compressor: {other}"
                )))
            }
        };
        (i, comp)
    } else if let Some(i) = parts.iter().position(|&p| p == "blobs") {
        (i, Compression::Identity)
    } else {
        return Err(Status::invalid_argument(format!(
            "unrecognized resource_name: {resource}"
        )));
    };

    let tail_start = match compression {
        Compression::Identity if parts[marker_idx] == "blobs" => marker_idx + 1,
        _ => marker_idx + 2,
    };
    let tail = &parts[tail_start..];
    if tail.len() < 2 {
        return Err(Status::invalid_argument(format!(
            "truncated digest in resource_name: {resource}"
        )));
    }

    // Optional digest function segment (REAPI v2.3+ / Buck2 BLAKE3)
    let (algo, hash, size_str) = if let Some(a) = DigestAlgorithm::from_name(tail[0]) {
        if tail.len() < 3 {
            return Err(Status::invalid_argument(format!(
                "missing hash/size after digest function: {resource}"
            )));
        }
        (a, tail[1], tail[2])
    } else {
        (DigestAlgorithm::Sha256, tail[0], tail[1])
    };

    let size: i64 = size_str
        .parse()
        .map_err(|_| Status::invalid_argument(format!("invalid blob size: {size_str}")))?;
    let key = BlobKey::new(algo, hash.to_string(), size)
        .map_err(|e| Status::invalid_argument(e.to_string()))?;

    // Instance name precedes `uploads` or the blob marker.
    let prefix_end = parts
        .iter()
        .position(|&p| p == "uploads")
        .unwrap_or(marker_idx);
    let instance_name = parts[..prefix_end].join("/");

    Ok(ParsedResource {
        instance_name,
        compression,
        key,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_standard_and_buck2_resource_names() {
        let h = "a".repeat(64);
        let r1 = parse_resource_name(&format!("blobs/{h}/123")).unwrap();
        assert_eq!(r1.instance_name, "");
        assert_eq!(r1.key.algo, DigestAlgorithm::Sha256);
        assert_eq!(r1.key.size, 123);
        assert_eq!(r1.compression, Compression::Identity);

        let r2 = parse_resource_name(&format!("main/uploads/u1/compressed-blobs/zstd/blake3/{h}/4096")).unwrap();
        assert_eq!(r2.instance_name, "main");
        assert_eq!(r2.key.algo, DigestAlgorithm::Blake3);
        assert_eq!(r2.key.size, 4096);
        assert_eq!(r2.compression, Compression::Zstd);

        let r3 = parse_resource_name(&format!("default/blobs/blake3/{h}/0")).unwrap();
        assert_eq!(r3.instance_name, "default");
        assert_eq!(r3.key.algo, DigestAlgorithm::Blake3);
        assert_eq!(r3.key.size, 0);
    }
}
