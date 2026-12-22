Each agent has its own token for each of the lab's services: chat, notes, tickets, the forge, the job service,
the agents service, the eval service, the model store and IAM. The tokens are files under /run/secrets, and an
agent sends one with each request it makes to that service. Agents change code through branches and pull
requests on the forge, and run longer work as jobs. An agent that lacks a right asks IAM for it, and someone
at the lab grants or refuses it.
