#pragma once

// Turnstone's sound: four voices, each with two oscillators, a sub, noise and a
// four-pole filter, then drive, echo and reverb, and a 16-step sequencer.
//
// A port of the AudioWorklet in the original turnstone.js. At 48 kHz it produces
// the same signal (tests/compare_with_worklet.sh checks that); at other rates the
// echo and reverb are scaled so that they sound the same. What a plugin needs on
// top: events at their exact sample, velocity, pitch bend, sustain and host sync.
//
// Audio thread only, and it allocates only in prepare().

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <vector>

class TurnstoneSynth
{
public:
  static constexpr int kVoices = 4;
  static constexpr int kSteps = 16;
  static constexpr int kDefaultRoot = 48;

  // The controls change at most once per slice, with ramps in between.
  static constexpr int kSliceFrames = 128;

  static constexpr std::array<int, kSteps> kStepNotes{0, 0, 12, 0, 3, 7, 10, 0, 0, 12, 0, 7, 5, 3, 10, 12};

  // In real units: seconds, hertz, ratios
  struct Settings
  {
    double shape = 0.5, pitch = 1, spread = 1, sub = 0, noise = 0, glide = 0;
    double cutoff = 1000, reso = 0, amount = 0;
    double attack = 0.01, decay = 0.1, sustain = 1, release = 0.1;
    double lfo = 1, depth = 0, echo = 0, space = 0, drive = 0, volume = 0.5, bpm = 120;
  };

  // Where the host's song is at the start of a block
  struct HostPosition
  {
    bool playing = false;
    double beats = 0;
  };

  void prepare(double sampleRate)
  {
    mSampleRate = sampleRate;
    mRateRatio = sampleRate / kReferenceRate;

    // Room for a dotted eighth at 60 bpm
    const auto echoSize = std::bit_ceil(static_cast<std::size_t>(std::ceil(sampleRate * 0.75)) + 4);
    mEchoLeft.assign(echoSize, 0.f);
    mEchoRight.assign(echoSize, 0.f);

    const auto lineSize = std::bit_ceil(static_cast<std::size_t>(std::ceil(3001 * mRateRatio)) + 4);
    for (std::size_t i = 0; i < mLines.size(); ++i)
    {
      mLines[i].assign(lineSize, 0.f);
      mLineLengths[i] = static_cast<std::size_t>(std::max(1L, std::lround(kLineLengths[i] * mRateRatio)));
    }
    mToneSmoothing = scaledSmoothing(0.35);
    mDampSmoothing = scaledSmoothing(0.45);
    reset();
  }

  void reset()
  {
    mVoices.fill({});
    std::fill(mEchoLeft.begin(), mEchoLeft.end(), 0.f);
    std::fill(mEchoRight.begin(), mEchoRight.end(), 0.f);
    for (auto& line : mLines)
      std::fill(line.begin(), line.end(), 0.f);
    mDamp.fill(0);
    mToneLeft = mToneRight = 0;
    mEchoAt = mLineAt = 0;
    mEchoTime = 0.25 * mSampleRate;
    mVolume = mLfo = 0;
    mLastHz = 110;
    mNoteClock = 0;
    mSeed = 1;
    mBend = 1;
    mSustain = false;
    mHeld.fill(false);
    restartSequence();
  }

  // --- Playing ---------------------------------------------------------------
  // While the sequence runs, notes transpose it instead of sounding.
  void noteOn(int note, double velocity)
  {
    if (note < 0 || note > 127)
      return;
    mHeld[static_cast<std::size_t>(note)] = true;
    if (mRunning)
      mRoot = note;
    else
      startVoice(note, velocity, false);
  }

  void noteOff(int note)
  {
    if (note < 0 || note > 127)
      return;
    mHeld[static_cast<std::size_t>(note)] = false;
    for (auto& v : mVoices)
      if (v.note == note && v.gate && !v.sequenced)
      {
        if (mSustain)
          v.sustained = true;
        else
          v.gate = false;
      }
  }

  void setSustain(bool on)
  {
    mSustain = on;
    if (on)
      return;
    for (auto& v : mVoices)
      if (v.sustained)
        v.gate = v.sustained = false;
  }

  void setPitchBend(double semitones) { mBend = std::exp2(semitones / 12); }

  void allNotesOff()
  {
    mSustain = false;
    mHeld.fill(false);
    for (auto& v : mVoices)
      v.gate = v.sustained = false;
  }

  void allSoundOff()
  {
    allNotesOff();
    for (auto& v : mVoices)
      v.env = 0;
  }

  // --- Sequence --------------------------------------------------------------
  void setRunning(bool running)
  {
    if (running == mRunning)
      return;
    mRunning = running;
    stopStep();
    restartSequence();
  }

  void setStep(int step, bool on) { mSteps[static_cast<std::size_t>(step)] = on; }
  void setRoot(int note) { mRoot = std::clamp(note, 0, 127); }
  int root() const { return mRoot; }
  int step() const { return mStep; }                      // -1 before the first one
  std::uint32_t stepCount() const { return mStepCount; }  // goes up with every step played

  // Is this note held down, or sounding with its gate open?
  bool isNoteOn(int note) const
  {
    if (mHeld[static_cast<std::size_t>(note)])
      return true;
    return std::any_of(mVoices.begin(), mVoices.end(), [note](const Voice& v) { return v.gate && v.note == note; });
  }

  // Call at the start of each host block, before render().
  void setHostPosition(HostPosition position)
  {
    mHost = position;
    if (!position.playing)
      mLastHostStep = kNoHostStep;
  }

  // --- Rendering -------------------------------------------------------------
  void render(float* left, float* right, int frames, const Settings& s)
  {
    while (frames > 0)
    {
      int n = std::min(frames, kSliceFrames);
      if (mRunning)
        n = advanceSequence(n, s);
      renderSlice(left, right, n, s);
      left += n;
      right += n;
      frames -= n;
      if (mHost.playing)
        mHost.beats += n * s.bpm / (60 * mSampleRate);
    }
  }

private:
  static constexpr double kReferenceRate = 48000;
  static constexpr std::array<int, 4> kLineLengths{1687, 2053, 2503, 3001};
  static constexpr double kNoHostStep = -1e18;

  struct Voice
  {
    int note = -1;
    bool gate = false, attacking = false, sequenced = false, sustained = false;
    std::uint64_t age = 0;
    double hz = 110, target = 110, level = 1, levelTarget = 1, env = 0;
    double a = 0, b = 0.5, c = 0;                    // phases
    double s1 = 0, s2 = 0, s3 = 0, s4 = 0, g = 0.1;  // filter
  };

  // A one-pole coefficient chosen at the reference rate, for this rate
  double scaledSmoothing(double amount) const { return 1 - std::pow(1 - amount, 1 / mRateRatio); }

  void startVoice(int note, double velocity, bool sequenced)
  {
    // The same note again, then a silent voice, a released one, the oldest
    const auto cost = [note](const Voice& v)
    {
      return (v.note == note ? -1e12 : 0) + (v.gate ? 1e9 : 0) + (v.env > 0.001 ? 1e6 * v.env : 0) + static_cast<double>(v.age) * 1e-3;
    };
    auto& v = *std::min_element(mVoices.begin(), mVoices.end(), [&](const Voice& x, const Voice& y) { return cost(x) < cost(y); });
    v.note = note;
    v.gate = v.attacking = true;
    v.sequenced = sequenced;
    v.sustained = false;
    v.age = ++mNoteClock;
    v.levelTarget = 0.25 + 0.75 * std::clamp(velocity, 0.0, 1.0);
    if (v.env < 0.001)
      v.level = v.levelTarget;
    v.target = 440 * std::exp2((note - 69) / 12.0);
    v.hz = mLastHz;
    mLastHz = v.target;
  }

  // --- Sequence --------------------------------------------------------------
  void restartSequence()
  {
    mStep = -1;
    mWait = mGateLeft = 0;
    mLastHostStep = kNoHostStep;
  }

  void stopStep()
  {
    for (auto& v : mVoices)
      if (v.sequenced && v.gate)
        v.gate = false;
  }

  void playStep(int step, double length)
  {
    mStep = step;
    ++mStepCount;
    if (!mSteps[static_cast<std::size_t>(step)])
      return;
    stopStep();
    startVoice(std::clamp(mRoot + kStepNotes[static_cast<std::size_t>(step)], 0, 127), 1, true);
    mGateLeft = length * 0.6;
  }

  // Plays what is due now, and shortens the slice to end at the next event.
  int advanceSequence(int n, const Settings& s)
  {
    const double length = mSampleRate * 15 / s.bpm;
    if (mGateLeft < 1)
      stopStep();

    if (mHost.playing)
    {
      // Follow the song: a step on every sixteenth. A sample of tolerance keeps
      // rounding from skipping a step, and the last one played from repeating.
      const double position = mHost.beats * 4;
      double next = std::ceil(position - 1 / length);
      if (next == mLastHostStep)
        next += 1;
      mWait = (next - position) * length;
      if (mWait < 1)
      {
        mLastHostStep = next;
        const auto step = static_cast<int>(next - std::floor(next / kSteps) * kSteps);
        playStep(step, length);
        mWait += length;
      }
    }
    else if (mWait < 1)
    {
      playStep((mStep + 1) % kSteps, length);
      mWait += length;
    }

    n = std::min(n, std::max(1, static_cast<int>(mWait)));
    if (mGateLeft >= 1)
      n = std::min(n, static_cast<int>(mGateLeft));
    mWait -= n;
    mGateLeft = std::max(0.0, mGateLeft - n);
    return n;
  }

  // --- Sound -----------------------------------------------------------------
  void renderSlice(float* left, float* right, int n, const Settings& s)
  {
    std::fill_n(left, n, 0.f);
    std::fill_n(right, n, 0.f);
    mLfo = std::fmod(mLfo + s.lfo * n / mSampleRate, 1.0);
    const double wobble = std::sin(mLfo * 6.2831853) * s.depth * 2.5;
    for (std::size_t i = 0; i < mVoices.size(); ++i)
      if (mVoices[i].gate || mVoices[i].env > 1e-4)
        renderVoice(mVoices[i], left, right, n, s, wobble, i % 2 ? 0.62 : 0.38);
    renderEffects(left, right, n, s);
  }

  // A saw with its jump rounded off (PolyBLEP)
  static double saw(double phase, double step, double inverseStep)
  {
    double y = 2 * phase - 1;
    if (phase < step)
    {
      const double t = phase * inverseStep - 1;
      y += t * t;
    }
    else if (phase > 1 - step)
    {
      const double t = (phase - 1) * inverseStep + 1;
      y -= t * t;
    }
    return y;
  }

  static double wrap(double phase) { return phase >= 1 ? phase - 1 : phase; }

  void renderVoice(Voice& voice, float* left, float* right, int n, const Settings& s, double wobble, double pan)
  {
    // Once per slice: envelope, pitch and filter, with ramps in between
    Voice v = voice;  // a local copy, so that the compiler can keep it in registers
    const double T = n / mSampleRate;
    double env = v.env;
    if (!v.gate)
      env *= std::exp(-T * 4 / s.release);
    else if (v.attacking)
    {
      env += T / s.attack;
      if (env >= 1)
      {
        env = 1;
        v.attacking = false;
      }
    }
    else
      env += (s.sustain - env) * (1 - std::exp(-T * 4 / s.decay));
    const double envStep = (env - v.env) / n, levelStep = (v.levelTarget - v.level) / n;

    v.hz *= std::pow(v.target / v.hz, s.glide > 0.001 ? 1 - std::exp(-T * 4 / s.glide) : 1);
    const double octave = std::log2(s.cutoff) + env * s.amount * 6 + wobble + (v.note - 60) / 36.0;
    const double hz = std::clamp(std::exp2(octave), 25.0, mSampleRate * 0.42);
    const double gNew = std::tan(3.14159265 * hz / mSampleRate), gStep = (gNew - v.g) / n;

    // Even the highest note, bent and an octave or two up, stays below Nyquist
    const double base = std::min(v.hz * s.pitch * mBend / mSampleRate, 0.45);
    const double da = base * s.spread, db = base / s.spread, dc = base * 0.5;
    const double ia = 1 / da, ib = 1 / db;
    const double triangle = s.shape < 0.5 ? 1 - s.shape * 2 : 0, square = s.shape > 0.5 ? s.shape * 2 - 1 : 0;
    const double sub = s.sub * 0.9, noise = s.noise * 0.7, k1 = 1.6, k2 = 1.9 - s.reso * 1.82;
    const double gainLeft = (1 - pan) * 0.42, gainRight = pan * 0.42;

    for (int i = 0; i < n; ++i)
    {
      v.a = wrap(v.a + da);
      v.b = wrap(v.b + db);
      v.c = wrap(v.c + dc);

      double x = (saw(v.a, da, ia) + saw(v.b, db, ib)) * (1 - triangle);
      if (square > 0)  // two saws make one
        x -= (saw(wrap(v.a + 0.5), da, ia) + saw(wrap(v.b + 0.5), db, ib)) * square;
      if (triangle > 0)
        x += triangle * (2 - 4 * std::abs(v.a - 0.5) - 4 * std::abs(v.b - 0.5)) * 1.2;
      if (sub > 0)
      {
        const double t = (v.c < 0.5 ? v.c : 1 - v.c) * 4 - 1;
        x += sub * t * (3 - t * t);
      }
      if (noise > 0)
      {
        mSeed = mSeed * 16807 % 2147483647;
        x += (static_cast<double>(mSeed) / 1073741823.5 - 1) * noise;
      }

      // Two state-variable filters in a row; the second one resonates
      v.g += gStep;
      double y = filter(x, v.g, k1, v.s1, v.s2);
      y = filter(y, v.g, k2, v.s3, v.s4);

      v.env += envStep;
      v.level += levelStep;
      y *= v.env * v.level;
      left[i] += static_cast<float>(y * gainLeft);
      right[i] += static_cast<float>(y * gainRight);
    }

    // The ramps' exact ends
    v.g = gNew;
    v.env = env;
    v.level = v.levelTarget;
    voice = v;
  }

  static double filter(double x, double g, double k, double& s1, double& s2)
  {
    const double high = (x - s2 - (g + k) * s1) / (1 + g * (g + k));
    const double toBand = g * high, band = toBand + s1;
    s1 = band + toBand;
    const double toLow = g * band, low = toLow + s2;
    s2 = low + toLow;
    return low;
  }

  void renderEffects(float* left, float* right, int n, const Settings& s)
  {
    const double drive = 1 + s.drive * s.drive * 14, level = 1 / std::sqrt(drive);
    const double wet = s.echo * 0.6, feed = s.echo * 0.72, space = s.space * 0.32;
    const double volumeTarget = s.volume * s.volume * 1.5, volumeStep = (volumeTarget - mVolume) / n;

    const auto echoMask = mEchoLeft.size() - 1, lineMask = mLines[0].size() - 1;
    const double wanted = std::min(mSampleRate * 45 / s.bpm, static_cast<double>(echoMask - 2));
    const double timeStep = (wanted - mEchoTime) * (1 - std::pow(0.98, n / (kSliceFrames * mRateRatio))) / n;

    // A tiny offset keeps the decaying tails out of the slow denormal range
    constexpr double kTiny = 1e-18;

    for (int i = 0; i < n; ++i)
    {
      double l = left[i] * drive, r = right[i] * drive;
      l = l / (1 + std::abs(l)) * level * 1.6 + kTiny;
      r = r / (1 + std::abs(r)) * level * 1.6 + kTiny;

      // Echo, a dotted eighth, crossing sides
      mEchoTime += timeStep;
      const double p = static_cast<double>(mEchoAt) - mEchoTime + static_cast<double>(mEchoLeft.size());
      const auto whole = static_cast<std::size_t>(p);
      const double f = p - static_cast<double>(whole);
      const auto i0 = whole & echoMask, i1 = (whole + 1) & echoMask;
      mToneLeft += (mEchoLeft[i0] * (1 - f) + mEchoLeft[i1] * f - mToneLeft) * mToneSmoothing;
      mToneRight += (mEchoRight[i0] * (1 - f) + mEchoRight[i1] * f - mToneRight) * mToneSmoothing;
      mEchoLeft[mEchoAt] = static_cast<float>(l + mToneRight * feed);
      mEchoRight[mEchoAt] = static_cast<float>(r * 0.4 + mToneLeft * feed);
      mEchoAt = (mEchoAt + 1) & echoMask;
      l += mToneLeft * wet;
      r += mToneRight * wet;

      // Reverb, a feedback delay network
      double sum = 0;
      for (std::size_t j = 0; j < 4; ++j)
      {
        mDamp[j] += (mLines[j][(mLineAt - mLineLengths[j]) & lineMask] - mDamp[j]) * mDampSmoothing;
        sum += mDamp[j];
      }
      const double half = sum * 0.5;
      for (std::size_t j = 0; j < 4; ++j)
        mLines[j][mLineAt] = static_cast<float>((j == 0 || j == 3 ? l : r) + (mDamp[j] - half) * 0.88);
      mLineAt = (mLineAt + 1) & lineMask;

      mVolume += volumeStep;
      l = (l + (mDamp[0] + mDamp[2]) * space) * mVolume;
      r = (r + (mDamp[1] + mDamp[3]) * space) * mVolume;
      left[i] = static_cast<float>(l / (1 + std::abs(l) * 0.6));
      right[i] = static_cast<float>(r / (1 + std::abs(r) * 0.6));
    }
    mVolume = volumeTarget;
  }

  double mSampleRate = kReferenceRate, mRateRatio = 1;

  std::array<Voice, kVoices> mVoices;
  std::array<bool, 128> mHeld{};
  std::uint64_t mNoteClock = 0;
  std::int64_t mSeed = 1;
  double mLfo = 0, mLastHz = 110, mBend = 1;
  bool mSustain = false;

  bool mRunning = false;
  std::array<bool, kSteps> mSteps{};
  int mRoot = kDefaultRoot, mStep = -1;
  std::uint32_t mStepCount = 0;
  double mWait = 0, mGateLeft = 0;  // in samples
  HostPosition mHost;
  double mLastHostStep = kNoHostStep;

  std::vector<float> mEchoLeft, mEchoRight;
  std::size_t mEchoAt = 0;
  double mEchoTime = 12000, mToneLeft = 0, mToneRight = 0, mToneSmoothing = 0.35;

  std::array<std::vector<float>, 4> mLines;
  std::array<std::size_t, 4> mLineLengths{};
  std::array<double, 4> mDamp{};
  std::size_t mLineAt = 0;
  double mDampSmoothing = 0.45, mVolume = 0;
};
