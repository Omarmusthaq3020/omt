## Deploying this app to Azure Web App (Container) using ACR

This guide shows the commands to:
- build the Docker image locally
- push it to Azure Container Registry (ACR)
- create an Azure Web App for Containers and point it to the ACR image

Prerequisites
- Azure CLI installed and logged in (`az login`)
- An Azure subscription
- Resource group to use (or create one)

Example variables (adjust):
```
RESOURCE_GROUP=my-rg
LOCATION=eastus
ACR_NAME=myacr12345
APP_NAME=my-vmmigrate-app
IMAGE_NAME=vmmigrate:latest
```

1) Create resource group (if needed)
```bash
az group create -n $RESOURCE_GROUP -l $LOCATION
```

2) Create Azure Container Registry
```bash
az acr create -n $ACR_NAME -g $RESOURCE_GROUP --sku Standard --admin-enabled true
```

3) Build and push image to ACR
```bash
# log in to ACR
az acr login -n $ACR_NAME

# build locally and push
docker build -t $ACR_NAME.azurecr.io/$IMAGE_NAME .
docker push $ACR_NAME.azurecr.io/$IMAGE_NAME
```

4) Create Azure App Service plan and Web App for Containers
```bash
az appservice plan create -g $RESOURCE_GROUP -n ${APP_NAME}-plan --is-linux --sku B1

az webapp create -g $RESOURCE_GROUP -p ${APP_NAME}-plan -n $APP_NAME --deployment-container-image-name $ACR_NAME.azurecr.io/$IMAGE_NAME
```

5) Configure the web app to authenticate to ACR (if using admin-enabled ACR)
```bash
# fetch ACR admin credentials
ACR_USERNAME=$(az acr credential show -n $ACR_NAME --query username -o tsv)
ACR_PASSWORD=$(az acr credential show -n $ACR_NAME --query passwords[0].value -o tsv)

az webapp config container set -g $RESOURCE_GROUP -n $APP_NAME --docker-custom-image-name $ACR_NAME.azurecr.io/$IMAGE_NAME --docker-registry-server-url https://$ACR_NAME.azurecr.io --docker-registry-server-user $ACR_USERNAME --docker-registry-server-password $ACR_PASSWORD
```

6) Open the app
```bash
az webapp browse -g $RESOURCE_GROUP -n $APP_NAME
```

Notes
- For CI/CD, you can use GitHub Actions to build and push the image on push to `main`.
- If you prefer Azure Container Instances or Azure App Service managed image builds, adapt accordingly.
