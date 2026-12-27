const fs = require('fs');
const vm = require('vm');
const path = require('path');
const source = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const start = source.indexOf('function tomlString');
const end = source.indexOf('function renderConfig');
if (start < 0 || end < 0) throw new Error('Configuration builder functions not found');
const context = {
  state: {
    selectedInstance: 'inst-a',
    instances: [{id:'inst-a', instance_name:'office-gw', network_name:'Office'}]
  }
};
context.globalThis = context;
vm.runInNewContext(source.slice(start, end) + '\nglobalThis.build = buildTomlFromBuilder;', context);
const fields = {
  network_name:{value:'office-main'}, network_secret:{value:'secret-value'}, hostname:{value:'office-gw'},
  ipv4:{value:''}, ipv6:{value:'fd00:2021::10/64'}, ipv6_listener:{value:'tcp://[::]:11010'},
  mtu:{value:'1360'}, default_protocol:{value:'udp'}, dev_name:{value:'et-office-a'},
  peers:{value:'tcp://peer.example.com:11010 | peer-key'}, listeners:{value:'tcp://0.0.0.0:11010'},
  mapped_listeners:{value:'tcp://203.0.113.10:11010'}, proxy_networks:{value:'192.168.10.0/24,10.10.10.0/24'},
  routes:{value:'10.20.0.0/16'}, exit_nodes:{value:'10.144.144.1'}, stun_servers:{value:'stun.example.com:3478'},
  tcp_stun_servers:{value:''}, stun_servers_v6:{value:''}, tcp_whitelist:{value:''}, udp_whitelist:{value:''},
  socks5_proxy:{value:'socks5://127.0.0.1:1080'}, relay_network_whitelist:{value:'office-*'},
  socks5_server_port:{value:'1080'}, multi_thread_count:{value:'4'}, socket_mark:{value:'42'},
  vpn_client_cidr:{value:'10.10.0.0/24'}, vpn_wireguard_listen:{value:'0.0.0.0:11011'}, vpn_private_key:{value:''}, vpn_clients:{value:'alice=10.10.0.2/24'},
  dhcp:{checked:true}, enable_encryption:{checked:true}, disable_ipv6:{checked:false}, latency_first:{checked:true},
  enable_exit_node:{checked:false}, no_tun:{checked:false}, use_smoltcp:{checked:false}, enable_manual_routes:{checked:false},
  bind_device:{checked:true}, multi_thread:{checked:true}, disable_p2p:{checked:false}, p2p_only:{checked:false},
  lazy_p2p:{checked:true}, need_p2p:{checked:false}, disable_tcp_hole_punching:{checked:false},
  disable_udp_hole_punching:{checked:false}, disable_sym_hole_punching:{checked:true}, disable_upnp:{checked:true},
  enable_udp_fec:{checked:false}, enable_udp_fec_kcp:{checked:false}, enable_udp_fec_quic:{checked:false},
  relay_all_peer_rpc:{checked:false}, enable_kcp_proxy:{checked:false}, disable_kcp_input:{checked:false},
  enable_quic_proxy:{checked:false}, disable_quic_input:{checked:false}, proxy_forward_by_system:{checked:false},
  enable_relay_network_whitelist:{checked:true}
};
const form = {elements: fields};
const toml = context.build(form);
if (!toml.includes('[[peer]]') || !toml.includes('[[proxy_network]]') || !toml.includes('enable_manual_routes = true') || toml.indexOf('[flags]') > toml.indexOf('ipv6_listener =')) {
  throw new Error('Generated TOML is missing expected sections or route flags');
}
const invalidFields = {...fields, disable_p2p:{checked:true}, p2p_only:{checked:true}};
let conflictRejected = false;
try { context.build({elements: invalidFields}); } catch (e) { conflictRejected = true; }
if (!conflictRejected) throw new Error('Conflicting P2P modes were not rejected');
process.stdout.write(toml);
