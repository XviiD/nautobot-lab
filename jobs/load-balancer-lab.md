# F5-liknande load balancer-labb

Detta är en **helt fiktiv** datamängd för Nautobots inbyggda Load Balancers
(Nautobot 3.0 eller senare), inte ett F5-plugin eller ett flöde mot en verklig
BIG-IP. Den använder endast dokumentationsadresser (TEST-NET) och
`.example`-domäner. Inga nätverksanrop, API-tokens, certifikat eller
privata nycklar används.

## Importera

1. Synka den här Git-branchen i **Extensibility → Git Repositories**, med **Jobs**
   aktiverat som content. Använd gärna en separat Git-repository-post i
   labbet om du inte vill byta branch på din befintliga.
2. Aktivera jobbet **Import load balancer lab from Git** under **Jobs**.
3. Kör först med **Provläge** markerat. Jobbet skapar data i en transaktion,
   loggar antalet objekt och rullar sedan tillbaka samtliga inventoryändringar.
4. Kör igen utan Provläge för att spara.
5. Gå till **Load Balancers → Virtual Servers** och öppna exempelvis
   `LB-LAB-api-https`. Följ länkarna vidare till Pool, Pool Members,
   Health Check Monitor och Certificate Profiles.

Jobbet läser [data/load-balancer-lab.yaml](../data/load-balancer-lab.yaml).
Alla nya objekt är avgränsade till namn med `LB-LAB`, tenant och IPAM
namespace `LB-LAB`. Ett separat DCIM-labb ger en fiktiv aktiv/passiv
BIG-IP-enhetsgrupp som tilldelas VIP:arna. Jobbet ändrar inte befintliga
globala statusdefinitioner; Nautobots ordinarie Active, Maintenance och
Failed ska finnas för respektive objekttyp. Inga befintliga olika objekt
skrivs över: vid kollision avbryts hela importen, och en oförändrad
omkörning skapar inga dubbletter. Jobbet tar aldrig bort objekt. Ge endast Run på jobbet till betrodda
labbadministratörer eftersom det skapar modellobjekt via Nautobots ORM.

## Vad du får i GUI

| Virtual Server | VIP | Typ | Pool | Medlemmar |
|---|---|---|---|---:|
| LB-LAB-shop-https | 192.0.2.10:443 | L7 HTTPS, TLS offload | shop-http, Round Robin | 2 |
| LB-LAB-api-https | 192.0.2.20:443 | L7 HTTPS, SNAT pool | api-https, Least Connections | 3 |
| LB-LAB-dns-udp | 192.0.2.53:53 | L4 UDP | dns, Round Robin | 2 |
| LB-LAB-api-legacy-tcp | 192.0.2.20:10443 | L4 TCP (disabled) | api-https (delad pool) | 3 (delade) |

Totalt 4 Virtual Servers, 3 Pools, 7 Pool Members, 3 Health Check Monitors,
3 Certificate Profiles, 3 IPAM-prefix, 10 IP-adresser, 2 DCIM Devices och
1 Device Redundancy Group. Poolmedlemmarna får Active, Maintenance och Failed
för att visualisera olika tillstånd; detta är statisk simulerad status, inte
resultat av faktiska health checks. Certifikatprofilerna innehåller
endast typ och ett fiktivt utgångsdatum.

Nautobot modellerar bl.a. VIP, port, protokoll, pool, algoritm, SNAT,
certifikatmetadata och monitorintervall. F5-specifika iRules, HTTP
monitor send/receive, persistence och fullständig BIG-IP-konfiguration
ingår inte i denna datamängd.

Se [Nautobots modellbeskrivning](https://docs.nautobot.com/projects/core/en/stable/user-guide/core-data-model/load-balancers/).

## Testning

Nautobot laddar Python-filer under jobs/ rekursivt vid Git-synk.
Tester ligger därför i lab_tests/ utanför jobbpaketet.
Integrationstester finns i `lab_tests/test_load_balancer_lab.py`: provläge,
objektrelationer, oförändrad omkörning, nativen i GUI/API och kollisionsskydd.
Kör dem endast i en isolerad Nautobot-testmiljö med repot på Python-sökvägen:

```bash
PYTHONPATH="$PWD" nautobot-server test lab_tests.test_load_balancer_lab lab_tests.test_git_job_loading --noinput
```
