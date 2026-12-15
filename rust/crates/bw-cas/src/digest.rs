use bw_proto::reapi::{digest_function, Digest};
use sha2::{Digest as Sha2Digest, Sha256};
use std::fmt;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum CasError {
    #[error("unsupported digest function: {0}")]
    UnsupportedDigestFunction(i32),
    #[error("invalid digest: {0}")]
    InvalidDigest(String),
    #[error("digest mismatch: expected {expected}, got {actual}")]
    DigestMismatch { expected: String, actual: String },
    #[error("missing blob in CAS: {0}")]
    MissingBlob(String),
    #[error("protobuf decode error: {0}")]
    ProtoDecode(#[from] prost::DecodeError),
    #[error("i/o error: {0}")]
    Io(#[from] std::io::Error),
}

pub type Result<T> = std::result::Result<T, CasError>;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum DigestAlgorithm {
    Sha256,
    Blake3,
}

impl DigestAlgorithm {
    pub fn from_proto(value: i32) -> Result<Self> {
        match digest_function::Value::try_from(value) {
            // REAPI v2.0/2.1 clients omit digest_function (0 = UNKNOWN) to mean SHA256.
            Ok(digest_function::Value::Unknown) | Ok(digest_function::Value::Sha256) => {
                Ok(Self::Sha256)
            }
            Ok(digest_function::Value::Blake3) => Ok(Self::Blake3),
            _ => Err(CasError::UnsupportedDigestFunction(value)),
        }
    }

    pub fn from_name(name: &str) -> Option<Self> {
        match name.to_ascii_lowercase().as_str() {
            "sha256" | "sha-256" => Some(Self::Sha256),
            "blake3" => Some(Self::Blake3),
            _ => None,
        }
    }

    pub fn to_proto(self) -> i32 {
        match self {
            Self::Sha256 => digest_function::Value::Sha256 as i32,
            Self::Blake3 => digest_function::Value::Blake3 as i32,
        }
    }

    pub fn dir_name(self) -> &'static str {
        match self {
            Self::Sha256 => "sha256",
            Self::Blake3 => "blake3",
        }
    }

    pub fn hash_hex(self, data: &[u8]) -> String {
        match self {
            Self::Sha256 => {
                let mut h = Sha256::new();
                h.update(data);
                hex::encode(h.finalize())
            }
            Self::Blake3 => blake3::hash(data).to_hex().to_string(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct BlobKey {
    pub algo: DigestAlgorithm,
    pub hash: String,
    pub size: i64,
}

impl BlobKey {
    pub fn new(algo: DigestAlgorithm, hash: String, size: i64) -> Result<Self> {
        let hash = hash.to_ascii_lowercase();
        if size < 0 {
            return Err(CasError::InvalidDigest(format!("negative size: {size}")));
        }
        if hash.len() != 64 || !hash.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(CasError::InvalidDigest(format!(
                "expected 64 hex chars, got {hash:?}"
            )));
        }
        Ok(Self { algo, hash, size })
    }

    pub fn from_proto(algo: DigestAlgorithm, d: &Digest) -> Result<Self> {
        Self::new(algo, d.hash.clone(), d.size_bytes)
    }

    pub fn to_proto(&self) -> Digest {
        Digest {
            hash: self.hash.clone(),
            size_bytes: self.size,
        }
    }

    pub fn from_bytes(algo: DigestAlgorithm, data: &[u8]) -> Self {
        Self {
            algo,
            hash: algo.hash_hex(data),
            size: data.len() as i64,
        }
    }

    pub fn verify(&self, data: &[u8]) -> Result<()> {
        if data.len() as i64 != self.size {
            return Err(CasError::DigestMismatch {
                expected: format!("{}/{}", self.hash, self.size),
                actual: format!("size={}", data.len()),
            });
        }
        let actual = self.algo.hash_hex(data);
        if actual != self.hash {
            return Err(CasError::DigestMismatch {
                expected: self.hash.clone(),
                actual,
            });
        }
        Ok(())
    }

    pub fn empty(algo: DigestAlgorithm) -> Self {
        Self::from_bytes(algo, b"")
    }
}

impl fmt::Display for BlobKey {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}:{}/{}", self.algo.dir_name(), self.hash, self.size)
    }
}
