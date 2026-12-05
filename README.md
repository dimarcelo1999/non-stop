# Padel Manager — Next Padel

Primeira versão da aplicação web para organizar torneios Non Stop.

## O que já está incluído
- Dashboard com identidade visual inspirada no logótipo Next Padel.
- Criação de Non Stops com nome, categoria (F5/F4/M5/M4/Outro), data, número de campos e equipas.
- Histórico persistente de torneios numa base de dados SQLite (`padel_manager.db`).
- Página pública simples para consultar os nomes das equipas através de um link.
- Migração automática dos campos novos para uma base de dados criada pela versão inicial, sem apagar os torneios existentes.

## Executar no Mac

```bash
cd padel_manager
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Abre `http://127.0.0.1:8000` no navegador.

## Onde ficam guardados os torneios?
Na primeira execução é criado o ficheiro `padel_manager.db` na pasta principal do projeto. Não apagues esse ficheiro: contém os torneios registados. Faz cópias de segurança regulares.

## Próximas etapas
Geração de rondas, distribuição automática pelos campos, introdução/correção de resultados, classificação, equipas aleatórias e equilibradas por nível, e autenticação antes de disponibilizar a gestão online.

**Nota:** nesta versão o armazenamento é local ao Mac. Para os jogadores consultarem a página pública através da Internet, será necessário alojar a aplicação num servidor online.


## Página pública de espetador

Cada Non Stop tem um link público próprio, apresentado no ecrã de planeamento. O link pode ser aberto na televisão, num telemóvel ou noutro computador ligado à mesma rede do Mac. A página é apenas de consulta: não permite alterar equipas, jogos ou resultados.

A página recebe notificações do servidor quando uma ação de gestão altera o Non Stop. Não faz atualizações periódicas por iniciativa do espetador. Depois de terminado, o link continua a mostrar a classificação final e o resumo das rondas. Se o Non Stop for eliminado, o link deixa de estar disponível.

Para abrir o link noutros dispositivos da rede, o iniciador da aplicação escuta na rede local (`0.0.0.0:8000`). Se o macOS perguntar, permite as ligações de entrada para o Python. O Mac e a televisão/telemóvel devem estar ligados à mesma rede Wi-Fi ou LAN.
