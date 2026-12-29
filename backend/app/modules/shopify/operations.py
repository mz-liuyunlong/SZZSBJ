import re

CREATE = """mutation($p:ProductCreateInput!){
 productCreate(product:$p){
 product{id handle status tags}
 userErrors{field message}}}"""
PRICE = """mutation($id:ID!,$v:[ProductVariantsBulkInput!]!){
 productVariantsBulkUpdate(productId:$id,variants:$v){
 productVariants{id}
 userErrors{field message}}}"""
MEDIA = """mutation($p:ProductUpdateInput!,$m:[CreateMediaInput!]!){
 productUpdate(product:$p,media:$m){
 product{id}
 userErrors{field message}}}"""
ACTIVE = """mutation($p:ProductUpdateInput!){
 productUpdate(product:$p){
 product{id}
 userErrors{field message}}}"""
PUBLISH = """mutation($id:ID!,$pub:ID!){
 publishablePublish(id:$id,input:[{publicationId:$pub}]){
 publishable{... on Product{id}}
 userErrors{field message}}}"""
DETAILS = "vendor createdAt publishedAt descriptionHtml"
VARIANT_FIELDS = (
    "id sku price compareAtPrice inventoryItem{tracked} "
    "inventoryQuantity inventoryPolicy availableForSale image{url}"
)
GET = (
    """query($id:ID!,$pub:ID!){
 product(id:$id){
 id title handle tags status """
    + DETAILS
    + """ publishedOnPublication(publicationId:$pub)
 variants(first:2){
 nodes{"""
    + VARIANT_FIELDS
    + """}}
 media(first:40){
 nodes{id status ... on MediaImage{image{url}}} pageInfo{hasNextPage}}}}"""
)
DUP = """query($sku:String!,$title:String!,$h:ProductIdentifierInput!){
 productByIdentifier(identifier:$h){id}
 productVariants(first:50,query:$sku){nodes{sku product{id}} pageInfo{hasNextPage}}
 products(first:50,query:$title){nodes{id title} pageInfo{hasNextPage}}}"""


def quoted(k):
    return '"' + re.sub(r'([\\":()])', r"\\\1", k) + '"'
