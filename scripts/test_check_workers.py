"""CL-923: how many workers check.sh gives the API tests, and what it says about their time. The lines under test are taken from check.sh itself; the machines are made up."""

import os
import re
import subprocess
import unittest
from pathlib import Path

CHECK = (Path(__file__).resolve().parents[1] / "scripts/check.sh").read_text(encoding="utf-8")
CHOOSE = re.search(r"^choose_api_workers\(\) \{\n.*?^}\n", CHECK, re.DOTALL | re.MULTILINE)[0]
READ = CHECK[CHECK.index("api_threads=$(") : CHECK.index("# CL-923: pytest's output is also kept")]
TIME = CHECK[CHECK.index("api_limit=30\n") : CHECK.index("# CL-857: the one test that shows")]
GB = 1024 * 1024  # in kB, as /proc/meminfo counts


def bash(script, **env):
    done = subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + script],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def choose(threads, cores, available):
    return bash(CHOOSE + 'choose_api_workers "$1" "$2" "$3"\necho "$api_workers $api_workers_why"'.replace("$1", str(threads)).replace("$2", str(cores)).replace("$3", str(available)))


def read_from(threads, listed, meminfo, getconf=None, sysctl=None, **env):
    """The real reading, with programs that answer for another machine, each only to its own question. None: the program is not there."""

    def says(name, asked, text):
        return f"{name}() {{ return 127; }}\n" if text is None else f"{name}() {{ [ \"$*\" = '{asked}' ] && printf '%s' '{text}'; }}\n"

    fakes = says("nproc", "", threads) + says("getconf", "_NPROCESSORS_ONLN", getconf) + says("lscpu", "-p=Core,Socket", listed)
    asked = '[ "$2" = /proc/meminfo ] &&'
    fakes += "awk() { return 2; }\n" if meminfo is None else f"awk() {{ {asked} printf '%s' '{meminfo}' | command awk \"$1\"; }}\n"
    if sysctl is not None:
        fakes += f"sysctl() {{ echo {sysctl}; }}\n"
    return bash(fakes + CHOOSE + READ + 'echo "$api_workers $api_workers_why"', **env)


def time_line(workers, seconds, **env):
    done = f"api_out=/dev/stdin api_workers={workers}\n"
    return bash(done + TIME.replace('"$api_out"', f'<<<"11520 passed, 6 warnings in {seconds}s"'), **env)


def threads_of(cores):
    """What `lscpu -p=Core,Socket` prints for so many cores with two threads each."""
    return "# comment\n" + "".join(f"{n},0\n" for n in range(cores)) * 2


class Workers(unittest.TestCase):
    def test_ten_or_eight_only_from_sixteen_real_cores_with_the_memory_for_it(self):
        for threads, cores, available, wanted in (
            (32, 16, 38 * GB, "10 16 real cores, 38.0 GB of memory available"),
            (16, 16, 20 * GB, "10 16 real cores, 20.0 GB of memory available"),
            (32, 16, 20 * GB - 1, "8 16 real cores, 19.9 GB of memory available; 10 workers need 20"),
            (16, 16, 10 * GB, "8 16 real cores, 10.0 GB of memory available; 10 workers need 20"),
            (32, 16, 10 * GB - 1, "4 9.9 GB of memory available; 8 workers need 10"),
            (16, 8, 60 * GB, "4 8 real cores; 8 workers need 16"),
            (30, 15, 60 * GB, "4 15 real cores; 8 workers need 16"),
            (8, 16, 60 * GB, "4 only 8 threads are for this run; 8 workers need 16"),
            (6, 6, 60 * GB, "4 6 real cores; 8 workers need 16"),
            (5, 5, 60 * GB, "3 fewer than 6 threads"),
        ):
            with self.subTest(threads=threads, cores=cores, available=available):
                self.assertEqual(choose(threads, cores, available), wanted)

    def test_what_is_not_known_never_gives_eight_or_ten(self):
        for threads, cores, available, wanted in (
            ("", 16, 60 * GB, "3 fewer than 6 threads"),
            (32, "", 60 * GB, "4 the number of real cores could not be read"),
            (32, "sixteen", 60 * GB, "4 the number of real cores could not be read"),
            (32, 16, "", "4 the available memory could not be read"),
            (32, 16, -1, "4 the available memory could not be read"),
        ):
            with self.subTest(threads=threads, cores=cores, available=available):
                self.assertEqual(choose(threads, cores, available), wanted)

    def test_the_machine_is_read_in_real_cores_and_available_memory(self):
        memory = f"MemTotal: {64 * GB} kB\nMemFree: {GB} kB\nMemAvailable: {19 * GB} kB\n"
        self.assertEqual(read_from("32\n", threads_of(16), memory), "8 16 real cores, 19.0 GB of memory available; 10 workers need 20")
        self.assertEqual(read_from("32\n", threads_of(16), memory.replace(str(19 * GB), str(30 * GB))), "10 16 real cores, 30.0 GB of memory available")
        self.assertEqual(read_from("16\n", threads_of(8), memory), "4 8 real cores; 8 workers need 16")
        self.assertEqual(read_from("32\n", None, memory), "4 the number of real cores could not be read")
        self.assertEqual(read_from("32\n", threads_of(16), None), "4 the available memory could not be read")

    def test_a_ci_runner_a_laptop_and_a_mac_get_no_more_than_before(self):
        self.assertEqual(read_from("4\n", threads_of(2), f"MemAvailable: {14 * GB} kB\n"), "3 fewer than 6 threads")
        self.assertEqual(read_from("16\n", threads_of(8), f"MemAvailable: {28 * GB} kB\n"), "4 8 real cores; 8 workers need 16")
        for cores in (8, 16):  # a Mac has no nproc, lscpu or /proc; what its sysctl would answer is not asked
            self.assertEqual(read_from(None, None, None, getconf=f"{cores}\n", sysctl=cores), "4 the number of real cores could not be read")

    def test_the_setting_goes_above_the_choice(self):
        memory = f"MemAvailable: {38 * GB} kB\n"
        self.assertEqual(read_from("32\n", threads_of(16), memory, CHL_API_TEST_WORKERS="5"), "5 CHL_API_TEST_WORKERS is set")

    def test_the_limit_warns_for_four_eight_and_ten(self):
        for workers in (4, 8, 10):
            self.assertIn("WARNING", time_line(workers, "30.01"))
            self.assertEqual(time_line(workers, "29.99"), "API tests: 11520 passed in 29.99 s (limit 30 s)")

    def test_another_count_or_ci_gives_the_numbers_alone(self):
        for line in (time_line(3, "48.25"), time_line(8, "48.25", CI="true"), time_line(8, "48.25", CHL_API_TEST_WORKERS="8")):
            self.assertNotIn("WARNING", line)
            self.assertIn("11520 passed in 48.25 s", line)


if __name__ == "__main__":
    unittest.main()
