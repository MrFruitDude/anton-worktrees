//! Experiment-only adapter to preserve the archive crate's framing and donor search.
pub mod bulk {
    use anyhow::Result;
    use std::sync::Arc;
    use zstandard::{
        CompressionLevel, Decoder, DecoderDictionary, DecoderOptions, Encoder, EncoderDictionary,
        EncoderOptions,
    };

    pub struct Compressor {
        codec: Encoder,
        options: EncoderOptions,
        dictionary: Option<EncoderDictionary<'static>>,
    }

    impl Compressor {
        pub fn new(level: i32) -> Result<Self> {
            Self::with_dictionary(level, &[])
        }

        pub fn with_dictionary(level: i32, bytes: &[u8]) -> Result<Self> {
            let mut codec = Self {
                codec: Encoder::new(),
                options: EncoderOptions::default(),
                dictionary: None,
            };
            codec.set_dictionary(level, bytes)?;
            Ok(codec)
        }

        pub fn set_dictionary(&mut self, level: i32, bytes: &[u8]) -> Result<()> {
            self.options.compression_level = CompressionLevel::try_new(level)?;
            self.dictionary = if bytes.is_empty() {
                None
            } else {
                Some(EncoderDictionary::from_shared(Arc::<[u8]>::from(bytes))?)
            };
            Ok(())
        }

        pub fn compress(&mut self, bytes: &[u8]) -> Result<Vec<u8>> {
            match &self.dictionary {
                Some(dictionary) => Ok(self.codec.encode_all_with_prepared_dict_and_options(
                    bytes,
                    dictionary,
                    self.options,
                )?),
                None => Ok(self.codec.encode_all_with_options(bytes, self.options)?),
            }
        }
    }

    pub struct Decompressor<'a> {
        codec: Decoder,
        dictionary: Option<DecoderDictionary<'a>>,
    }

    impl Decompressor<'static> {
        pub fn new() -> Result<Self> {
            Self::with_dictionary(&[])
        }

        pub fn with_dictionary(bytes: &[u8]) -> Result<Self> {
            let mut codec = Self {
                codec: Decoder::new(),
                dictionary: None,
            };
            codec.set_dictionary(bytes)?;
            Ok(codec)
        }

        pub fn set_dictionary(&mut self, bytes: &[u8]) -> Result<()> {
            self.dictionary = if bytes.is_empty() {
                None
            } else {
                Some(DecoderDictionary::from_shared(Arc::<[u8]>::from(bytes))?)
            };
            Ok(())
        }

        pub fn decompress(&mut self, bytes: &[u8], raw: usize) -> Result<Vec<u8>> {
            let options = DecoderOptions {
                max_output_size: Some(raw),
                single_frame: true,
                ..DecoderOptions::default()
            };
            match &self.dictionary {
                Some(dictionary) => Ok(self
                    .codec
                    .decode_all_with_prepared_dict_and_options(bytes, dictionary, options)?),
                None => Ok(self.codec.decode_all_with_options(bytes, options)?),
            }
        }
    }
}

pub mod dict {
    pub fn from_samples(_: &[Vec<u8>], _: usize) -> anyhow::Result<Vec<u8>> {
        anyhow::bail!("dictionary training is outside this directory-capture experiment")
    }
}
