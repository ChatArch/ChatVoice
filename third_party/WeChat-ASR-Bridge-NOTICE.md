# WeChat ASR Bridge / Doubao VoiceGenie protocol attribution

The experimental Doubao web ASR wire envelope in
`src/chatvoice/doubao_web_protocol.py` is adapted from
`experiments/doubao_asr/protocol.py` in
https://github.com/kuxiaowo/wechat-asr-bridge
at commit `bce9b6b4825e6fb8c7a9d0d02a0d31a90dd3d2f2`.

The normal visitor initialization and session event sequence in the ChatVoice
adapter also follow that project's documented experiment. ChatVoice supplies
its own asynchronous transport, resource bounds, recorder lifecycle and UI
integration. The public frontend application identifier is not an account API
credential. This is an unofficial web-protocol integration, not an affiliation
with or an API availability guarantee from the upstream service.

## Original license

MIT License

Copyright (c) 2026 kuxiaowo

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
