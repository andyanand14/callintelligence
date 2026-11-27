# Audio fixtures

Tiny real-container files used by `tests/unit/test_audio.py` and `tests/unit/test_pipeline_service.py`
to exercise the FLAC and M4A property readers.

- Content: 1 s synthetic 440 Hz sine, 16 kHz, mono. No speech, no personal data.
- Generated once, locally, with ffmpeg 9.1. CI never regenerates them.
- `tests/unit/test_audio.py::test_fixture_sha256_is_pinned` fails if a file is replaced.

## Commands

```
ffmpeg -hide_banner -loglevel error -y -f lavfi \
  -i "sine=frequency=440:sample_rate=16000:duration=1" -ac 1 \
  -fflags +bitexact -flags:a +bitexact -map_metadata -1 \
  tests/fixtures/audio/tiny.flac

ffmpeg -hide_banner -loglevel error -y -f lavfi \
  -i "sine=frequency=440:sample_rate=16000:duration=1" -ac 1 \
  -fflags +bitexact -flags:a +bitexact -map_metadata -1 \
  -c:a aac -b:a 32k tests/fixtures/audio/tiny.m4a
```

## sha256

```
24aed6e59d23bdc3cb3cbf8715d190627a14ce6c1cbd72f904528eed8f0f826e  tiny.flac
f80cd27baf32897872d9ca79968695c2de6ba35566b7e5f3475e131ae64d59b9  tiny.m4a
```

If you regenerate a file on purpose, update this table and the pinned hashes in the test together.
