# Does Nomad Karaoke use AI?

Short answer: some machine learning is involved, but no generative AI creates any of the music, voices or visuals.

"AI" means a lot of different things these days, so here is exactly what happens when a karaoke video is made, and what does each part. Everything below is software Andrew Beveridge has built over the last few years. The pipeline code is free and open source in this repository, so anyone can download and run it (the lyrics transcription and language-model steps call external services, AudioShake, Claude and Gemini, which need their own accounts). The easiest way to use it is the website: [gen.nomadkaraoke.com](https://gen.nomadkaraoke.com).

## How a karaoke video is made

1. **Removing the vocals.** An audio separation model splits the original recording into vocals and instrumental. The backing track you get is the real instrumental from the original song with the lead vocals taken out. Nothing is re-created or synthesized. This uses [python-audio-separator](https://github.com/nomadkaraoke/python-audio-separator), an open source tool Andrew built that many other karaoke makers also use.

2. **Timing the lyrics.** A speech recognition model ([AudioShake](https://developer.audioshake.ai/transcribe-lyrics)) listens to the isolated vocals and works out when each word is sung.

3. **Fixing the lyrics.** Speech recognition makes mistakes, so the software compares what it heard against the published lyrics for the song and fixes the differences. Most of that is simple matching rules. For the trickier cases the system asks a language model (Claude or Gemini) to suggest corrections.

4. **Human review.** A person checks the lyrics and timing before the video is rendered: fixing any wrong words, adjusting timing where needed, and choosing whether to keep the backing vocals in.
   - On the self-serve site, that person is you, in the review screen. If the automated checks are fully confident the lyrics and timing are right, the review step can be skipped.
   - For "Made for you" and Fiverr orders, Andrew reviews every song himself.

5. **The video.** The title screen, fonts and lyric styling are Nomad Karaoke's own design. The video is rendered by our own code using ffmpeg. Nothing in the video is AI-generated (unless you upload your own background image or video, in which case it's whatever you chose).

In short: specialised models do the heavy lifting on the audio and the first draft of the lyrics, and a person checks the result before it's finished (except on the self-serve site when the automated checks are fully confident, as above).

## Try it yourself

New accounts at [gen.nomadkaraoke.com](https://gen.nomadkaraoke.com) normally get 1 free credit (there's an automated check to stop people farming free credits with multiple accounts), so you can make one karaoke video for free and see the whole process. It takes about 15 minutes, with very little effort from you.
