// Renders the test scenes with the C++ synth, for compare_with_worklet.sh, and
// checks the parts of the sequencer that the worklet doesn't have.
#include "../src/turnstone_synth.h"

#include <cstdio>
#include <cstdlib>

namespace
{
constexpr double kRate = 48000;
constexpr int kBlock = 128, kBlocks = 1500;

// The same scenes are in compare.mjs
TurnstoneSynth::Settings scene(int i)
{
  TurnstoneSynth::Settings s{.shape = 0.5, .pitch = 1, .spread = 1.0013, .sub = 0.45, .noise = 0.0016, .glide = 0.00864,
                             .cutoff = 518, .reso = 0.5, .amount = 0.48, .attack = 0.0037, .decay = 0.226, .sustain = 0.3, .release = 0.307,
                             .lfo = 0.23, .depth = 0.3, .echo = 0.35, .space = 0.35, .drive = 0.25, .volume = 0.6, .bpm = 110.4};
  if (i == 1) { s.shape = 0.1; s.pitch = 2; s.reso = 0.95; s.attack = 0.2; s.drive = 0.9; s.echo = 1; s.space = 1; }
  if (i == 2) { s.shape = 0.9; s.noise = 0.5; s.glide = 0.4; s.cutoff = 6000; s.lfo = 12; s.depth = 1; s.bpm = 60; }
  return s;
}

void expect(bool condition, const char* what)
{
  if (condition)
    return;
  std::fprintf(stderr, "FAILED: %s\n", what);
  std::exit(1);
}

// Host sync: one step on every sixteenth, whatever the size of the blocks
void checkHostSync()
{
  for (const double bpm : {60.0, 97.3, 120.0, 174.0})
    for (const int block : {1, 32, 441, 512, 4096})
    {
      TurnstoneSynth synth;
      synth.prepare(44100);
      synth.setRunning(true);
      auto s = scene(0);
      s.bpm = bpm;
      std::vector<float> left(static_cast<std::size_t>(block)), right(left);
      long at = 0;
      for (; at < 44100 * 8; at += block)
      {
        synth.setHostPosition({true, static_cast<double>(at) * bpm / (60 * 44100.0)});
        synth.render(left.data(), right.data(), block, s);
      }
      const auto sixteenths = static_cast<long>(std::ceil((static_cast<double>(at) - 1) * bpm * 4 / (60 * 44100.0)));
      expect(std::labs(static_cast<long>(synth.stepCount()) - sixteenths) <= 1, "host sync plays every step once");
      expect(synth.step() == static_cast<int>((synth.stepCount() - 1) % 16), "host sync keeps the steps in order");
    }
}

void checkFreeRunning()
{
  TurnstoneSynth synth;
  synth.prepare(kRate);
  synth.setRunning(true);
  auto s = scene(0);
  s.bpm = 120;
  std::vector<float> left(480), right(480);
  for (int i = 0; i < 100 * 10; ++i)  // ten seconds, eight steps in each
    synth.render(left.data(), right.data(), 480, s);
  expect(synth.stepCount() == 80, "80 steps in ten seconds at 120 bpm");
}
}  // namespace

int main(int, char** argv)
{
  checkHostSync();
  checkFreeRunning();

  std::FILE* file = std::fopen(argv[1], "wb");
  for (int i = 0; i < 3; ++i)
  {
    TurnstoneSynth synth;
    synth.prepare(kRate);
    float left[kBlock], right[kBlock];
    for (int block = 0; block < kBlocks; ++block)
    {
      const int slot = block / 40, note = 36 + slot * 7 % 37;
      if (block < 1000 && block % 40 == 0) synth.noteOn(note, 1);
      if (block < 1000 && block % 40 == 25) synth.noteOff(note);
      synth.render(left, right, kBlock, scene(i));
      std::fwrite(left, sizeof(float), kBlock, file);
      std::fwrite(right, sizeof(float), kBlock, file);
    }
  }
  std::fclose(file);
}
