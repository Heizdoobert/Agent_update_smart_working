import pathlib
import subprocess

SH = pathlib.Path(__file__).resolve().parents[1] / "b1" / "inventory.sh"
SS = """LISTEN 0 4096 127.0.0.1:6379 0.0.0.0:* users:(("docker-proxy",pid=1,fd=7))
LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*
LISTEN 0 128 127.0.0.1:5037 0.0.0.0:* users:(("adb",pid=2,fd=8))
LISTEN 0 128 127.0.0.1:12154 0.0.0.0:* users:(("node",pid=3,fd=9))
LISTEN 0 128 [::1]:80 [::]:*
LISTEN 0 128 *:8085 *:*
LISTEN 0 128 172.17.0.1:3000 0.0.0.0:*
"""


def test_inventory(tmp_path: pathlib.Path) -> None:
  (tmp_path / "ss.txt").write_text(SS)
  (tmp_path / "dk.txt").write_text("web|0.0.0.0:3000->3000/tcp, 80/tcp\n")
  cmd = ["bash", str(SH), "--ss-file", str(tmp_path / "ss.txt"), "--docker-file", str(tmp_path / "dk.txt"),
         "--out-dir", str(tmp_path), "--ports-dir", str(tmp_path)]
  r = subprocess.run(cmd, capture_output=True, text=True)
  assert r.returncode == 0, r.stderr
  assert (tmp_path / "nft_ports.txt").read_text() == "80\n3000\n5037\n12154\n"
  assert (tmp_path / "inventory_ports.txt").read_text() == "53\n80\n3000\n5037\n6379\n8085\n12154\n"
  assert (tmp_path / "b1_inventory.txt").read_text() == ("127.0.0.53|53|unknown\n[::1]|80|unknown\n172.17.0.1|3000|unknown\n"
    "127.0.0.1|5037|adb\n127.0.0.1|6379|docker-proxy\n*|8085|unknown\n127.0.0.1|12154|node\n")
  md = (tmp_path / "b1_inventory.md").read_text()
  assert "| 172.17.0.1 | 3000 | unknown | unknown | unknown | reject-for-agent |" in md   # non-loopback local address is listed
  assert "- web: 0.0.0.0:3000->3000/tcp, 80/tcp" in md
  assert "| 127.0.0.1 | 6379 | docker-proxy | yes | yes | authenticated |" in md
  assert "| 127.0.0.53 | 53 | unknown | no | no | accepted D-3 |" in md
  assert "| [::1] | 80 | unknown | unknown | unknown | reject-for-agent |" in md
  assert "- node: 12154" in md
  assert subprocess.run(["bash", str(SH), "--nope"], capture_output=True).returncode == 2


def test_non_listener_lines_skipped(tmp_path: pathlib.Path) -> None:   # ss header / blank line must not leak into the nft set
  (tmp_path / "ss.txt").write_text("State Recv-Q Send-Q Local Address:Port Peer Address:Port\n\nLISTEN 0 128 127.0.0.1:5037 0.0.0.0:*\n")
  cmd = ["bash", str(SH), "--ss-file", str(tmp_path / "ss.txt"), "--out-dir", str(tmp_path), "--ports-dir", str(tmp_path)]
  subprocess.run(cmd, check=True)
  assert (tmp_path / "nft_ports.txt").read_text() == "5037\n"
