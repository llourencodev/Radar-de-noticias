# Certificados intermediários extras

Alguns sites enviam a cadeia de certificados incompleta. O navegador busca a peça que falta
sozinho; o Python não. Os arquivos `.pem` desta pasta são carregados junto com os certificados
do sistema em `app/http.py`.

Só entram aqui certificados **intermediários assinados por uma raiz que o sistema já confia**.
Eles não acrescentam confiança nova: a cadeia continua precisando terminar numa raiz do sistema.

| Arquivo | O que é | Origem | SHA-256 |
|---|---|---|---|
| `root-yr-by-x1.pem` | Let's Encrypt "Root YR", assinado pela ISRG Root X1 (usado pelo Portal da NF-e) | https://letsencrypt.org/certs/gen-y/root-yr-by-x1.pem | `07:26:39:D0:B1:40:D5:BF:FA:E1:6A:D9:C3:F6:CC:60:86:04:06:21:F5:1E:E6:1A:6D:46:A8:91:5C:07:CF:76` |
