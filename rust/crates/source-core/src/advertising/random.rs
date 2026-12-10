//! CPython integer-seeded MT19937 shuffle, solely for legacy visual ordering.
//! Not a security RNG. The input is the first 64 bits of the original MD5 digest.
const N: usize = 624;
const M: usize = 397;

struct Mt {
    state: [u32; N],
    index: usize,
}
impl Mt {
    fn seeded(seed: u64) -> Self {
        let keys = [seed as u32, (seed >> 32) as u32];
        let keys = if keys[1] == 0 { &keys[..1] } else { &keys[..] };
        let mut state = [0; N];
        state[0] = 19650218;
        for i in 1..N {
            state[i] = 1812433253u32
                .wrapping_mul(state[i - 1] ^ (state[i - 1] >> 30))
                .wrapping_add(i as u32);
        }
        let mut i = 1usize;
        let mut j = 0usize;
        for _ in 0..N.max(keys.len()) {
            state[i] = (state[i] ^ (state[i - 1] ^ (state[i - 1] >> 30)).wrapping_mul(1664525))
                .wrapping_add(keys[j])
                .wrapping_add(j as u32);
            i += 1;
            j += 1;
            if i >= N {
                state[0] = state[N - 1];
                i = 1;
            }
            if j >= keys.len() {
                j = 0;
            }
        }
        for _ in 0..N - 1 {
            state[i] = (state[i] ^ (state[i - 1] ^ (state[i - 1] >> 30)).wrapping_mul(1566083941))
                .wrapping_sub(i as u32);
            i += 1;
            if i >= N {
                state[0] = state[N - 1];
                i = 1;
            }
        }
        state[0] = 0x80000000;
        Self { state, index: N }
    }
    fn word(&mut self) -> u32 {
        if self.index == N {
            for i in 0..N {
                let x = (self.state[i] & 0x80000000) | (self.state[(i + 1) % N] & 0x7fffffff);
                self.state[i] =
                    self.state[(i + M) % N] ^ (x >> 1) ^ if x & 1 != 0 { 0x9908b0df } else { 0 };
            }
            self.index = 0;
        }
        let mut x = self.state[self.index];
        self.index += 1;
        x ^= x >> 11;
        x ^= (x << 7) & 0x9d2c5680;
        x ^= (x << 15) & 0xefc60000;
        x ^ (x >> 18)
    }
    fn below(&mut self, n: u32) -> usize {
        let bits = 32 - n.leading_zeros();
        loop {
            let r = self.word() >> (32 - bits);
            if r < n {
                return r as usize;
            }
        }
    }
}

pub(super) fn shuffle<T>(rows: &mut [T], seed: &str) {
    let digest = md5::compute(
        if seed.is_empty() {
            "default-seed"
        } else {
            seed
        }
        .as_bytes(),
    );
    let mut bytes = [0; 8];
    bytes.copy_from_slice(&digest.0[..8]);
    let mut rng = Mt::seeded(u64::from_be_bytes(bytes));
    for i in (1..rows.len()).rev() {
        rows.swap(i, rng.below((i + 1) as u32));
    }
}
