import contextlib
import copy
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('scoped_dhcp',Path(__file__).parent/'scoped_dhcp.py')
mod=importlib.util.module_from_spec(spec)
if Path(spec.origin).exists():spec.loader.exec_module(mod)

CFG={
    'bind_ip':'192.0.2.56','route_ip':'192.0.2.56','upstreams':['198.51.100.30'],
    'target':{'ip':'192.0.2.44','mac':'02:00:00:00:00:44'},
    'voice_targets':[{'ip':'192.0.2.14','mac':'02:00:00:00:00:14'},{'ip':'192.0.2.44','mac':'02:00:00:00:00:44'}],
    'router':{'host':'192.0.2.1'},
    'scoped_dhcp':{'interface':'eth0','gateway':'192.0.2.1'},
}

def cfg(**scoped):
    result=copy.deepcopy(CFG);result['scoped_dhcp'].update(scoped);return result

def lines(text):return [x for x in text.splitlines() if x and not x.startswith('#')]


class RenderedConfigTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(hasattr(mod,'render'),'Scoped DHCP generator not implemented')
        self.text=mod.render(CFG);self.lines=lines(self.text)
    def test_dns_listener_is_disabled_because_the_relay_owns_port_53(self):
        self.assertIn('port=0',self.lines)
    def test_clients_without_a_dhcp_host_entry_are_ignored(self):
        self.assertIn('dhcp-ignore=tag:!known',self.lines)
    def test_authoritative_answers_init_reboot_requests_yet_only_for_the_target(self):
        self.assertIn('dhcp-authoritative',self.lines)
        self.assertIn('dhcp-ignore=tag:!known',self.lines)
        self.assertEqual(len([x for x in self.lines if x.startswith('dhcp-host=')]),1)
    def test_address_pool_is_static_so_no_other_client_can_get_an_address(self):
        ranges=[x for x in self.lines if x.startswith('dhcp-range=')]
        self.assertEqual(len(ranges),1);self.assertIn(',static,',ranges[0])
    def test_exactly_one_host_entry_for_the_target_even_with_other_voice_targets(self):
        hosts=[x for x in self.lines if x.startswith('dhcp-host=')]
        self.assertEqual(hosts,['dhcp-host=02:00:00:00:00:44,192.0.2.44,604800'])
        self.assertNotIn('02:00:00:00:00:14',self.text)
    def test_uppercase_mac_is_normalised(self):
        c=copy.deepcopy(CFG);c['target']['mac']='02:00:00:00:00:4A'
        self.assertIn('dhcp-host=02:00:00:00:00:4a,192.0.2.44,604800',lines(mod.render(c)))
    def test_dns_option_is_the_relay_and_only_the_relay(self):
        dns=[x for x in self.lines if 'dns-server' in x]
        self.assertEqual(dns,['dhcp-option=option:dns-server,192.0.2.56'])
    def test_gateway_option_is_the_lan_router_so_the_default_route_survives(self):
        self.assertEqual([x for x in self.lines if 'option:router' in x],['dhcp-option=option:router,192.0.2.1'])
    def test_binds_only_the_named_interface_and_logs_leases(self):
        for expected in ['interface=eth0','bind-interfaces','log-dhcp']:self.assertIn(expected,self.lines)
    def test_netmask_follows_the_configured_prefix(self):
        self.assertIn('dhcp-range=192.0.2.0,static,255.255.255.0,604800',self.lines)


class ValidationTests(unittest.TestCase):
    def setUp(self):self.assertTrue(hasattr(mod,'render'),'Scoped DHCP generator not implemented')
    def test_missing_or_malformed_mac_is_rejected(self):
        for mac in [None,'','zz:00:00:00:00:44','02:00:00:00:44','02:00:00:00:00:44:55','02-00-00-00-00-44','02:00:00:00:00:44\ndhcp-host=*']:
            c=copy.deepcopy(CFG)
            if mac is None:del c['target']['mac']
            else:c['target']['mac']=mac
            with self.subTest(mac=mac),self.assertRaises(ValueError):mod.render(c)
    def test_lease_shorter_than_the_floor_is_rejected(self):
        self.assertGreaterEqual(mod.MIN_LEASE_SECONDS,86400)
        with self.assertRaises(ValueError):mod.render(cfg(lease_seconds=mod.MIN_LEASE_SECONDS-1))
        mod.render(cfg(lease_seconds=mod.MIN_LEASE_SECONDS))
    def test_addresses_must_share_one_subnet_and_not_collide(self):
        for scoped in [{'gateway':'198.51.100.1'},{'prefix_length':32},{'prefix_length':31}]:
            with self.subTest(scoped=scoped),self.assertRaises(ValueError):mod.render(cfg(**scoped))
        c=copy.deepcopy(CFG);c['target']['ip']='192.0.2.56'
        with self.assertRaises(ValueError):mod.render(c)
        c=copy.deepcopy(CFG);c['target']['ip']='192.0.2.1'
        with self.assertRaises(ValueError):mod.render(c)
    def test_missing_scoped_block_or_gateway_is_rejected(self):
        c=copy.deepcopy(CFG);del c['scoped_dhcp']
        with self.assertRaises(ValueError):mod.render(c)
        c=copy.deepcopy(CFG);del c['scoped_dhcp']['gateway']
        with self.assertRaises(ValueError):mod.render(c)
    def test_interface_name_cannot_inject_config_lines(self):
        for name in ['','eth0\nport=53','eth 0','a'*16,'../x']:
            with self.subTest(name=name),self.assertRaises(ValueError):mod.render(cfg(interface=name))


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(hasattr(mod,'main'),'Scoped DHCP launcher not implemented')
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.dir=Path(self.tmp.name);self.config=self.dir/'config.json'
        self.config.write_text(json.dumps(CFG))
    def run_main(self,*args,tty=False):
        out=io.StringIO()
        with contextlib.redirect_stdout(out),contextlib.redirect_stderr(io.StringIO()),patch.object(mod,'interactive',return_value=tty):
            return mod.main(['--config',str(self.config),*args],log_dir=self.dir),out.getvalue()
    def test_start_and_stop_refuse_noninteractive_execution_without_touching_the_system(self):
        for flag in ['--start','--stop']:
            with self.subTest(flag=flag),patch('subprocess.run') as run:
                rc,out=self.run_main(flag)
                self.assertNotEqual(rc,0);run.assert_not_called();self.assertIn('yourself',out)
    def test_check_is_read_only_and_prints_start_verify_and_stop_commands(self):
        with patch('subprocess.run') as run,patch.object(mod,'host_problems',return_value=[]),patch.object(mod,'syntax_problems',return_value=[]):
            rc,out=self.run_main('--check')
        self.assertEqual(rc,0);run.assert_not_called()
        self.assertIn('CHECK_ONLY',out);self.assertIn('systemd-run',out);self.assertIn('systemctl stop aisis-scoped-dhcp.service',out)
        self.assertIn('--verify',out)
    def test_check_fails_when_a_host_problem_is_found(self):
        with patch.object(mod,'host_problems',return_value=['UDP 67 already in use']),patch.object(mod,'syntax_problems',return_value=[]):
            rc,out=self.run_main('--check')
        self.assertNotEqual(rc,0);self.assertIn('UDP 67 already in use',out);self.assertNotIn('CHECK_ONLY',out)
    def test_start_command_uses_its_own_unit_never_the_system_dnsmasq_service(self):
        cmd=mod.start_command(Path('/private/dnsmasq-scoped.conf'))
        self.assertEqual(cmd[:2],['sudo','systemd-run']);self.assertIn('--unit=aisis-scoped-dhcp',cmd)
        self.assertIn('--conf-file=/private/dnsmasq-scoped.conf',cmd);self.assertIn('--keep-in-foreground',cmd)
        self.assertNotIn('dnsmasq.service',' '.join(cmd))
    def test_log_file_is_private_and_unique_per_run(self):
        with patch.object(mod,'host_problems',return_value=[]),patch.object(mod,'syntax_problems',return_value=[]):
            self.run_main('--check');self.run_main('--check')
        logs=sorted(self.dir.glob('aisis-scoped-dhcp-check-*.log'))
        self.assertEqual(len(logs),2)
        for log in logs:self.assertEqual(log.stat().st_mode&0o777,0o600)
if __name__=='__main__':unittest.main()
