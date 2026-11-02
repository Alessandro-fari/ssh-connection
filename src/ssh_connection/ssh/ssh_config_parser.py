import os
from pathlib import Path
from typing import Dict, List


class SshConfigParser:
    """Parser for SSH configuration files that organizes hosts into TEST and PROD sections"""
    
    @staticmethod
    def get_config_path() -> Path:
        """Path of the SSH config file used by the application: the one
        generated from the JSON inventory when that is active (see
        config.inventory), else the user's ~/.ssh/config as always."""
        from ..config import inventory
        if inventory.is_active():
            return inventory.ssh_config_path()
        return Path.home() / ".ssh" / "config"

    @staticmethod
    def parse_ssh_config(config_path: Path = None) -> Dict[str, List[str]]:
        """
        Parse SSH config file and extract hosts organized by TEST/PROD sections

        Args:
            config_path: Optional path override (defaults to ~/.ssh/config, or to the
                         active JSON inventory when there is one; an explicit path
                         always parses that text)

        Returns:
            Dict mapping section names (TEST, PROD) to lists of hostnames
        """
        if config_path is None:
            from ..config import inventory
            if inventory.is_active():
                # The inventory is the source: no text to parse.
                lists = inventory.host_lists()
                return {section: SshConfigParser.sort_hosts(lists.get(section, []))
                        for section in ("TEST", "PROD")}

        host_map = {"TEST": [], "PROD": []}
        current_section = None

        ssh_config_path = config_path or SshConfigParser.get_config_path()
        
        try:
            with open(ssh_config_path, 'r', encoding='utf-8') as file:
                for line in file:
                    line = line.strip()
                    
                    # Handle comment lines for section detection
                    if line.startswith("#"):
                        line_upper = line.upper()
                        if "TEST" in line_upper:
                            current_section = "TEST"
                        elif "PROD" in line_upper:
                            current_section = "PROD"
                    
                    # Handle Host lines
                    elif line.lower().startswith("host "):
                        parts = line.split()
                        if len(parts) > 1:
                            for i in range(1, len(parts)):
                                host = parts[i]
                                # Skip wildcard hosts and add to current section if defined
                                if host != "*" and "*" not in host and current_section:
                                    host_map[current_section].append(host)
        
        except FileNotFoundError:
            print(f"SSH config file not found: {ssh_config_path}")
        except Exception as e:
            print(f"Error parsing SSH config: {e}")

        return {section: SshConfigParser.sort_hosts(hosts) for section, hosts in host_map.items()}

    @staticmethod
    def sort_hosts(hosts: List[str]) -> List[str]:
        """Display order of a section: the jump host(s) (login*) first — the
        entry point of the environment — then the other hosts alphabetically
        (case-insensitive). A host listed twice in the config appears once."""
        unique = list(dict.fromkeys(hosts))
        return sorted(unique, key=lambda h: (not h.lower().startswith("login"), h.lower()))


if __name__ == "__main__":
    host_map = SshConfigParser.parse_ssh_config()
    print(host_map)