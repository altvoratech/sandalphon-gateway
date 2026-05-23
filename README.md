# Sandalphon Gateway

Proxy FastAPI com fallback automático entre provedores de API compatíveis com OpenAI.  
Envia requisições para o provedor primário (OpenAI) e, em caso de falha, redireciona automaticamente para o backup (DeepSeek).

## Comportamento de fallback

O gateway tenta o **provedor primário** primeiro. Se a resposta for um dos status abaixo — ou se o provedor estiver inalcançável (erro de rede/timeout) — a requisição é reenviada ao **backup** com o nome do modelo remapeado:

| Condição | Ação |
|---|---|
| `200`–`399` primário | Resposta retornada diretamente |
| Status `>= 400` no primário | Fallback ativado |
| Rede/timeout no primário | Fallback ativado |
| Ambos falham | `502` com detalhe dos erros |

No fallback, o campo `model` do body original é substituído pelo valor de `BACKUP_MODEL` (ex.: `gpt-4o` → `deepseek-chat`).

## Pré-requisitos

- Python 3.10+
- Pip

## Instalação

```bash
pip install -r requirements.txt
```

## Configuração

Copie o arquivo de exemplo e preencha as chaves de API:

```bash
cp .env.example .env
```

| Variável | Obrigatória | Padrão | Descrição |
|---|---|---|---|
| `PRIMARY_URL` | Não | `https://api.openai.com/v1/chat/completions` | URL do provedor primário |
| `PRIMARY_KEY` | Sim* | — | API key do provedor primário |
| `BACKUP_URL` | Não | `https://api.deepseek.com/v1/chat/completions` | URL do provedor backup |
| `BACKUP_KEY` | Sim* | — | API key do provedor backup |
| `BACKUP_MODEL` | Não | `deepseek-chat` | Modelo usado nas requisições de backup |

\* Pelo menos uma chave deve ser fornecida. Se ambas estiverem vazias, o proxy tenta ambos os providers em cada requisição e retorna `502` somente após a falha de cada um.

## Execução

```bash
python main.py
```

O servidor inicia em `http://127.0.0.1:3000`.

## Endpoints

### `GET /health`

Retorna o status do serviço e os provedores configurados.

```bash
curl http://127.0.0.1:3000/health
```

Resposta:

```json
{
  "status": "ok",
  "primary": "https://api.openai.com/v1/chat/completions",
  "backup": "https://api.deepseek.com/v1/chat/completions"
}
```

### `POST /v1/chat/completions`

Proxy compatível com a interface de chat completions da OpenAI. Aceita os mesmos parâmetros do body (`model`, `messages`, `stream`, etc.) e encaminha a requisição com fallback automático.

```bash
curl -X POST http://127.0.0.1:3000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "Olá!"}]
  }'
```

Requisições com `"stream": true` são retornadas como SSE (`text/event-stream`).
