"""Passwords, users, SSH and the lines: commands, sign-in and grading."""

from __future__ import annotations

from pathlib import Path

import pytest

from netlab.devices.management import Management, type7
from netlab.devices.switch import Switch
from netlab.grading.checks import check_device_hardening, check_remote_access
from netlab.ios.machine import CliSession
from netlab.network.reachability import connect_to_port, remote_login
from netlab.network.state import NetworkState
from netlab.persistence import load_session, save_session
from netlab.scenarios.schema import DeviceHardeningRequirement, RemoteAccessRequirement
from tests.unit.test_spanning_tree import INVALID, _configure, _lab, _show

ADDRESS = "10.0.0.254"
KEYS = "crypto key generate rsa modulus 1024"
SSH_ONLY = [
    "ip domain-name lab.local", KEYS, "ip ssh version 2", "username admin secret Adm1n",
    "line vty 0 4", "login local", "transport input ssh",
]


@pytest.fixture()
def lab() -> NetworkState:
    """PC-A next to SW1, which has an address on VLAN 1."""
    state = _lab({"SW1": ["Gi0/1"]}, ["PC-A"], [("SW1:Gi0/1", "PC-A:Ethernet0")])
    CliSession(state, "PC-A").execute("ip address 10.0.0.1 255.255.255.0")
    _configure(state, "SW1", "int vlan 1", f"ip address {ADDRESS} 255.255.255.0", "no shut")
    return state


def _run(state: NetworkState, device: str, *commands: str) -> list[str]:
    session = CliSession(state, device)
    return [session.execute(command) for command in ("enable", "conf t", *commands)][2:]


def _management(state: NetworkState) -> Management:
    switch = state.device("SW1")
    assert isinstance(switch, Switch)
    return switch.management


class TestCommands:
    def test_keys_need_a_domain_and_a_size(self, lab: NetworkState) -> None:
        assert _run(lab, "SW1", KEYS) == ["% Please define a domain-name first."]
        out = _run(lab, "SW1", "ip domain-name lab.local", "crypto key generate rsa", KEYS)
        assert out[1].startswith("% Give the size: crypto key generate rsa modulus")
        assert "The name for the keys will be: SW1.lab.local" in out[2]
        assert _management(lab).rsa_modulus == 1024

    def test_keys_need_a_hostname_of_its_own(self, lab: NetworkState) -> None:
        out = _run(lab, "SW1", "hostname Switch", "ip domain-name lab.local", KEYS)
        assert out[2] == "% Please define a hostname other than Switch."

    def test_version_2_needs_long_enough_keys(self, lab: NetworkState) -> None:
        out = _run(
            lab, "SW1", "ip domain-name lab.local", "crypto key generate rsa modulus 512",
            "ip ssh version 2",
        )
        assert out[2].startswith("% Please create RSA keys to enable SSH (and of atleast 768")
        assert "SSH Enabled - version 1.99" in _show(lab, "SW1", "show ip ssh")

    def test_show_ip_ssh(self, lab: NetworkState) -> None:
        assert _show(lab, "SW1", "show ip ssh").startswith("SSH Disabled - version 1.99")
        _run(lab, "SW1", *SSH_ONLY)
        assert _show(lab, "SW1", "show ip ssh").startswith("SSH Enabled - version 2.0")

    def test_line_mode(self, lab: NetworkState) -> None:
        session = CliSession(lab, "SW1")
        for command in ("enable", "conf t", "line vty 0 15"):
            session.execute(command)
        assert session.prompt() == "SW1(config-line)#"
        assert session.execute("transport input telnet ssh") == ""
        assert session.execute("do show ip ssh").startswith("SSH Disabled")
        session.execute("exit")
        assert session.prompt() == "SW1(config)#"

    @pytest.mark.parametrize(
        "command",
        ["line vty 1 4", "line console 1", "username admin", "username admin secret 9 x y"],
    )
    def test_mistakes_are_rejected(self, lab: NetworkState, command: str) -> None:
        output = _run(lab, "SW1", command)[0]
        assert output.startswith(("% Invalid input", "% Incomplete command")), output
        assert _management(lab) == Management()

    def test_transport_input_only_on_vty(self, lab: NetworkState) -> None:
        assert _run(lab, "SW1", "line con 0", "transport input ssh")[1].startswith("% ")

    def test_nothing_changes_the_default_configuration(self, lab: NetworkState) -> None:
        config = _show(lab, "SW1", "show running-config")
        assert "line " not in config and "username" not in config and "ip ssh" not in config

    def test_running_config(self, lab: NetworkState) -> None:
        _run(lab, "SW1", *SSH_ONLY, "exit", "enable secret Cl4ss", "service password-encryption",
             "line con 0", "password C0ns0le", "login", "exec-timeout 5")
        config = _show(lab, "SW1", "show running-config").splitlines()
        assert config[4:6] == ["service password-encryption", "hostname SW1"]
        assert any(line.startswith("enable secret 9 $9$") for line in config)
        assert any(line.startswith("username admin secret 9 $9$") for line in config)
        assert "Adm1n" not in "\n".join(config) and "Cl4ss" not in "\n".join(config)
        assert "ip domain name lab.local" in config and "ip ssh version 2" in config
        tail = config[config.index("line con 0") :]
        assert tail == [
            "line con 0", " exec-timeout 5 0", f" password 7 {type7('C0ns0le')}", " login",
            "line vty 0 4", " login local", " transport input ssh", "!end",
        ]

    def test_type7_is_the_well_known_cipher(self) -> None:
        assert type7("cisco", seed=2) == "02050D480809"  # the textbook example
        assert type7("cisco") == type7("cisco")  # the same in every session

    def test_survives_a_saved_session(
        self, lab: NetworkState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NETLAB_SESSIONS_DIR", str(tmp_path))
        _run(lab, "SW1", *SSH_ONLY)
        save_session("lab", "SW1", lab, 1)
        assert _management(load_session("lab")[1]) == _management(lab)


class TestSigningIn:
    def test_untouched_refuses_both(self, lab: NetworkState) -> None:
        assert remote_login(lab, "PC-A", ADDRESS, "telnet")[0] is False
        assert remote_login(lab, "PC-A", ADDRESS, "ssh")[0] is False
        assert connect_to_port(lab, "PC-A", ADDRESS, 23) is False

    def test_telnet_with_a_line_password(self, lab: NetworkState) -> None:
        _run(lab, "SW1", "line vty 0 4", "password cisco")
        assert remote_login(lab, "PC-A", ADDRESS, "telnet") == (True, "SW1")
        assert "Open" in _show(lab, "PC-A", "telnet 10.0.0.254")
        assert remote_login(lab, "PC-A", ADDRESS, "ssh")[0] is False  # no keys, no users

    def test_ssh_only(self, lab: NetworkState) -> None:
        _run(lab, "SW1", *SSH_ONLY)
        assert remote_login(lab, "PC-A", ADDRESS, "ssh", "admin") == (True, "SW1")
        assert remote_login(lab, "PC-A", ADDRESS, "telnet")[0] is False
        assert "Signed in to SW1 as admin" in _show(lab, "PC-A", "ssh -l admin 10.0.0.254")
        assert _show(lab, "PC-A", "ssh -l eve 10.0.0.254").endswith("% Authentication failed.")
        assert _show(lab, "PC-A", "telnet 10.0.0.254").endswith("refused by remote host")

    def test_ssh_needs_login_local(self, lab: NetworkState) -> None:
        _run(lab, "SW1", *SSH_ONLY, "login")
        connected, why = remote_login(lab, "PC-A", ADDRESS, "ssh", "admin")
        assert connected is False and "login local" in why

    def test_no_answer_without_a_path(self, lab: NetworkState) -> None:
        _run(lab, "SW1", *SSH_ONLY, "exit", "int vlan 1", "shutdown")
        assert remote_login(lab, "PC-A", ADDRESS, "ssh", "admin")[0] is None
        assert _show(lab, "PC-A", "ssh -l admin 10.0.0.254").endswith("not responding")

    def test_client_syntax(self, lab: NetworkState) -> None:
        assert _show(lab, "PC-A", "ssh -v 2 -l admin 10.0.0.254").startswith("% Connection")
        assert _show(lab, "PC-A", "ssh -v 1 -l admin 10.0.0.254").startswith(INVALID[:8])
        assert _show(lab, "PC-A", "ssh 10.0.0.254").startswith("% Invalid input")


def _access(protocol: str, allowed: bool = True, username: str | None = None):  # type: ignore[no-untyped-def]
    return RemoteAccessRequirement(
        id="x", category="x", description="x", points=10, source="PC-A", destination="SW1",
        address=ADDRESS, protocol=protocol, allowed=allowed, username=username,
    )


HARDENING = DeviceHardeningRequirement(
    id="x", category="x", description="x", points=10, device="SW1", enable_secret=True,
    password_encryption=True, console_login=True, ssh_version=2,
)


class TestGrading:
    def test_ssh_in_and_telnet_out(self, lab: NetworkState) -> None:
        assert not check_remote_access(lab, _access("ssh", username="admin")).passed
        refused = check_remote_access(lab, _access("telnet", allowed=False))
        assert not refused.passed  # the default vty lines still take telnet
        assert "transport input ssh" in refused.detail
        _run(lab, "SW1", *SSH_ONLY)
        assert check_remote_access(lab, _access("ssh", username="admin")).passed
        assert check_remote_access(lab, _access("telnet", allowed=False)).passed

    def test_cutting_the_device_off_does_not_count(self, lab: NetworkState) -> None:
        _run(lab, "SW1", *SSH_ONLY, "exit", "int vlan 1", "shutdown")
        outcome = check_remote_access(lab, _access("telnet", allowed=False))
        assert not outcome.passed and "stay reachable" in outcome.detail

    def test_hardening_in_steps(self, lab: NetworkState) -> None:
        outcome = check_device_hardening(lab, HARDENING)
        assert not outcome.passed and outcome.earned_fraction == 0
        _run(lab, "SW1", "enable secret Cl4ss", "service password-encryption")
        outcome = check_device_hardening(lab, HARDENING)
        assert outcome.earned_fraction == 0.5
        assert "line console 0" in outcome.detail and "ip ssh version 2" in outcome.detail
        _run(lab, "SW1", *SSH_ONLY, "exit", "line con 0", "password C0ns0le", "login")
        assert check_device_hardening(lab, HARDENING).passed


class TestAccessClass:
    """Only addresses the access list permits may sign in to the vty lines."""

    @pytest.fixture()
    def two_pcs(self) -> NetworkState:
        state = _lab(
            {"SW1": ["Gi0/1", "Gi0/2"]}, ["PC-A", "PC-B"],
            [("SW1:Gi0/1", "PC-A:Ethernet0"), ("SW1:Gi0/2", "PC-B:Ethernet0")],
        )
        CliSession(state, "PC-A").execute("ip address 10.0.0.1 255.255.255.0")
        CliSession(state, "PC-B").execute("ip address 10.0.0.2 255.255.255.0")
        _configure(state, "SW1", "int vlan 1", f"ip address {ADDRESS} 255.255.255.0", "no shut")
        return state

    def test_only_the_permitted_address_signs_in(self, two_pcs: NetworkState) -> None:
        _run(two_pcs, "SW1", *SSH_ONLY, "access-class 10 in", "exit",
             "access-list 10 permit host 10.0.0.1")
        assert remote_login(two_pcs, "PC-A", ADDRESS, "ssh", "admin") == (True, "SW1")
        connected, why = remote_login(two_pcs, "PC-B", ADDRESS, "ssh", "admin")
        assert connected is False
        assert why == "SW1: access-class 10 on the vty lines refuses 10.0.0.2: no entry permits it"
        assert _show(two_pcs, "PC-B", "ssh -l admin 10.0.0.254").endswith("refused by remote host")
        assert "!!!!!" in _show(two_pcs, "PC-B", "ping 10.0.0.254")  # only the lines refuse

    def test_a_missing_or_empty_list_lets_everyone_in(self, two_pcs: NetworkState) -> None:
        _run(two_pcs, "SW1", *SSH_ONLY, "access-class 10 in")
        assert remote_login(two_pcs, "PC-B", ADDRESS, "ssh", "admin")[0] is True
        _run(two_pcs, "SW1", "access-list 10 remark admins only")
        assert remote_login(two_pcs, "PC-B", ADDRESS, "ssh", "admin")[0] is True

    def test_named_and_extended_lists(self, two_pcs: NetworkState) -> None:
        _run(two_pcs, "SW1", *SSH_ONLY, "access-class ADMIN in", "exit",
             "ip access-list extended ADMIN", "deny tcp host 10.0.0.2 any eq 22",
             "permit ip any any")
        assert remote_login(two_pcs, "PC-A", ADDRESS, "ssh", "admin")[0] is True
        assert remote_login(two_pcs, "PC-B", ADDRESS, "ssh", "admin")[0] is False
        assert "Extended IP access list ADMIN" in _show(two_pcs, "SW1", "show access-lists")

    def test_commands_and_configuration(self, two_pcs: NetworkState) -> None:
        assert _run(two_pcs, "SW1", "line con 0", "access-class 10 in")[1].startswith("% ")
        assert _run(two_pcs, "SW1", "line vty 0 4", "access-class 10")[1].startswith("% ")
        assert _run(two_pcs, "SW1", "line vty 0 4", "access-class 10 out")[1].startswith("% ")
        _run(two_pcs, "SW1", "access-list 10 permit 10.0.0.0 0.0.0.255", "line vty 0 4",
             "access-class 10 in")
        config = _show(two_pcs, "SW1", "show running-config").splitlines()
        assert "access-list 10 permit 10.0.0.0 0.0.0.255" in config
        assert config[-4:] == ["line vty 0 4", " access-class 10 in", " login", "!end"]
        _run(two_pcs, "SW1", "line vty 0 4", "no access-class 10 in")
        assert "access-class" not in _show(two_pcs, "SW1", "show running-config")

    def test_switches_filter_no_interfaces(self, two_pcs: NetworkState) -> None:
        output = _run(two_pcs, "SW1", "int gi0/1", "ip access-group 10 in")[1]
        assert output.startswith("% Invalid input"), output

    def test_graded_as_refused(self, two_pcs: NetworkState) -> None:
        requirement = _access("ssh", allowed=False).model_copy(update={"source": "PC-B"})
        _run(two_pcs, "SW1", *SSH_ONLY)
        failed = check_remote_access(two_pcs, requirement)
        assert not failed.passed and "access-class" in failed.detail
        _run(two_pcs, "SW1", "line vty 0 4", "access-class 10 in", "exit",
             "access-list 10 permit host 10.0.0.1")
        assert check_remote_access(two_pcs, requirement).passed
        assert check_remote_access(two_pcs, _access("ssh", username="admin")).passed
