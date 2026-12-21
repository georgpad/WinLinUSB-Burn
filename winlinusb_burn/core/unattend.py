"""Generate ``autounattend.xml`` for Windows 10/11 setup customisation (like Rufus)."""

from __future__ import annotations

import re
from typing import Iterable
from xml.sax.saxutils import escape

from .protocol import WindowsOptions

_TOKEN = 'publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS"'
_INVALID_USER = re.compile(r'[\\/\[\]:;|=,+*?<>"@%]')


def validate_username(name: str) -> str:
    """Return an error message, or '' when the name is a valid local account name."""
    name = name.strip()
    if not name:
        return ""
    if len(name) > 20:
        return "Account name must be at most 20 characters."
    if _INVALID_USER.search(name) or name.endswith("."):
        return 'Account name contains invalid characters (\\ / [ ] : ; | = , + * ? < > " @ %).'
    if name.lower() in {"administrator", "guest", "defaultaccount", "system", "wdagutilityaccount"}:
        return "That account name is reserved by Windows."
    return ""


def needs_windows_pe_pass(opts: WindowsOptions) -> bool:
    """Return True when the generated answer file includes a ``windowsPE`` pass."""
    return bool(opts.bypass_hw_checks)


def _commands(cmds: list[tuple[str, str]], element: str = "RunSynchronousCommand", indent: str = "        ") -> str:
    out = []
    for i, (desc, cmd) in enumerate(cmds, 1):
        out.append(
            f'{indent}<{element} wcm:action="add">\n'
            f"{indent}  <Order>{i}</Order>\n"
            f"{indent}  <Description>{escape(desc)}</Description>\n"
            f"{indent}  <Path>{escape(cmd)}</Path>\n"
            f"{indent}</{element}>"
        )
    return "\n".join(out)


def generate_autounattend(opts: WindowsOptions, arches: Iterable[str] = ("amd64",)) -> str:
    arches = list(dict.fromkeys(arches)) or ["amd64"]
    sections: list[str] = []

    # ---- windowsPE: skip Windows 11 hardware requirement checks
    pe_cmds: list[tuple[str, str]] = []
    if opts.bypass_hw_checks:
        for value in ("BypassTPMCheck", "BypassSecureBootCheck", "BypassRAMCheck",
                      "BypassStorageCheck", "BypassCPUCheck"):
            pe_cmds.append(
                (f"Set {value} in LabConfig",
                 f"reg add HKLM\\SYSTEM\\Setup\\LabConfig /v {value} /t REG_DWORD /d 1 /f")
            )
    if pe_cmds:
        comps = []
        for arch in arches:
            comps.append(
                f'    <component name="Microsoft-Windows-Setup" processorArchitecture="{arch}" {_TOKEN}>\n'
                f"      <RunSynchronous>\n{_commands(pe_cmds)}\n      </RunSynchronous>\n"
                f"    </component>"
            )
        sections.append('  <settings pass="windowsPE">\n' + "\n".join(comps) + "\n  </settings>")

    # ---- specialize: registry tweaks applied before OOBE
    sp_cmds: list[tuple[str, str]] = []
    if opts.bypass_online_account:
        sp_cmds.append(
            ("Allow offline account creation during OOBE (BypassNRO)",
             "reg add HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\OOBE /v BypassNRO /t REG_DWORD /d 1 /f")
        )
    if opts.skip_privacy_questions:
        sp_cmds.append(
            ("Disable OOBE privacy experience",
             "reg add HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\OOBE /v DisablePrivacyExperience /t REG_DWORD /d 1 /f")
        )
    if opts.disable_bitlocker:
        sp_cmds.append(
            ("Prevent automatic BitLocker device encryption",
             "reg add HKLM\\SYSTEM\\CurrentControlSet\\Control\\BitLocker /v PreventDeviceEncryption /t REG_DWORD /d 1 /f")
        )
    if sp_cmds:
        comps = []
        for arch in arches:
            comps.append(
                f'    <component name="Microsoft-Windows-Deployment" processorArchitecture="{arch}" {_TOKEN}>\n'
                f"      <RunSynchronous>\n{_commands(sp_cmds)}\n      </RunSynchronous>\n"
                f"    </component>"
            )
        sections.append('  <settings pass="specialize">\n' + "\n".join(comps) + "\n  </settings>")

    # ---- oobeSystem: OOBE screens + optional local account
    user = opts.local_account.strip()
    oobe_parts: list[str] = []
    oobe_flags: list[str] = []
    if opts.bypass_online_account or user:
        oobe_flags.append("        <HideOnlineAccountScreens>true</HideOnlineAccountScreens>")
    if opts.skip_privacy_questions:
        oobe_flags.append("        <ProtectYourPC>3</ProtectYourPC>")
    if oobe_flags:
        oobe_parts.append("      <OOBE>\n" + "\n".join(oobe_flags) + "\n      </OOBE>")
    if user:
        u = escape(user)
        oobe_parts.append(
            "      <UserAccounts>\n"
            "        <LocalAccounts>\n"
            '          <LocalAccount wcm:action="add">\n'
            f"            <Name>{u}</Name>\n"
            f"            <DisplayName>{u}</DisplayName>\n"
            "            <Group>Administrators;Power Users</Group>\n"
            "            <Password>\n"
            "              <Value></Value>\n"
            "              <PlainText>true</PlainText>\n"
            "            </Password>\n"
            "          </LocalAccount>\n"
            "        </LocalAccounts>\n"
            "      </UserAccounts>"
        )
        # Blank password at first logon, then force the user to choose one.
        first = [
            ("Force password change on first logon", f'net user "{user}" /logonpasswordchg:yes'),
            ("Disable password expiration", "net accounts /maxpwage:unlimited"),
        ]
        cmds = []
        for i, (desc, cmd) in enumerate(first, 1):
            cmds.append(
                '          <SynchronousCommand wcm:action="add">\n'
                f"            <Order>{i}</Order>\n"
                f"            <Description>{escape(desc)}</Description>\n"
                f"            <CommandLine>{escape(cmd)}</CommandLine>\n"
                "          </SynchronousCommand>"
            )
        oobe_parts.append("      <FirstLogonCommands>\n" + "\n".join(cmds) + "\n      </FirstLogonCommands>")
    if oobe_parts:
        comps = []
        for arch in arches:
            comps.append(
                f'    <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="{arch}" {_TOKEN}>\n'
                + "\n".join(oobe_parts)
                + "\n    </component>"
            )
        sections.append('  <settings pass="oobeSystem">\n' + "\n".join(comps) + "\n  </settings>")

    body = "\n".join(sections)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!-- Generated by WinLinUSB-Burn -->\n"
        '<unattend xmlns="urn:schemas-microsoft-com:unattend" '
        'xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
        f"{body}\n"
        "</unattend>\n"
    )
